"""Targeted cancellation. Sidecar state avoids racing the queue worker's journal."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

ACTIVE = ('requested', 'working')

def read(path):
    return json.loads(path.read_text())

def write(path, value):
    tmp = path.with_name(path.name + '.' + str(uuid.uuid4()) + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    tmp.replace(path)

class Service:
    def __init__(self, root, data, home):
        self.root, self.data, self.home = Path(root), Path(data), Path(home)

    def paths(self, rid):
        rid = str(uuid.UUID(rid))
        directory = self.data / rid
        return directory/'request.json', directory/'ui-cycle.json', directory/'cancel.json'

    def query(self, database, sql, args):
        with sqlite3.connect((self.home/database).as_uri()+'?mode=ro', uri=True, timeout=3) as db:
            return db.execute(sql, args).fetchall()

    def locate(self, rid):
        request, jp, _ = self.paths(rid)
        state = read(request)
        if not jp.exists():
            return {'kind':'unsent' if state['status']=='waiting_for_chat' else 'unknown'}
        journal = read(jp)
        tid = state['threadId']
        if journal.get('threadId') != tid or not journal.get('prompt') or 'afterOrdinal' not in journal:
            return {'kind':'unknown'}
        matches = set()
        for turn, raw in self.query('thread_history_1.sqlite',
                'select turn_id,item_json from thread_items where thread_id=? and rollout_ordinal>?',
                (tid, journal['afterOrdinal'])):
            item = json.loads(raw)
            if item.get('type')=='userMessage' and any(p.get('type')=='text' and p.get('text')==journal['prompt'] for p in item.get('content',[])):
                matches.add(turn)
        queued = bool(journal.get('queueId') and self.query('queue_1.sqlite',
            'select id from queued_items where thread_id=? and id=?', (tid,journal['queueId'])))
        if len(matches)>1 or (matches and queued):
            return {'kind':'unknown'}
        if matches:
            turn = next(iter(matches))
            rows = self.query('thread_history_1.sqlite','select status from thread_turns where thread_id=? and turn_id=?',(tid,turn))
            outcome = rows[0][0] if rows else None
            latest = self.query('thread_history_1.sqlite','select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1',(tid,))
            if outcome=='inProgress' and latest==[(turn,'inProgress')]:
                return {'kind':'running','turnId':turn}
            if outcome in ('completed','failed','interrupted'):
                return {'kind':'finished','turnId':turn,'turnStatus':outcome}
            return {'kind':'unknown'}
        return {'kind':'queued','queueId':journal['queueId']} if queued else {'kind':'absent'}

    def view(self, rid):
        _, jp, cp = self.paths(rid)
        result = {'cancelOperation':read(cp) if cp.exists() else None}
        if result['cancelOperation'] and result['cancelOperation']['status'] in ACTIVE+('deleted','stopped'):
            return result
        live = self.locate(rid)
        if live['kind'] in ('queued','running'):
            j = read(jp)
            marker = j.get('cancelMarker', '[Codex Panel request: '+rid+']')
            if live['kind']=='queued' and marker not in ' '.join(j['prompt'].split())[:77]:
                result['cancelUnavailable']='Старый запрос: маркер скрыт в превью. Удалите его в Desktop.'
            else:
                result['cancelKind'] = 'delete' if live['kind']=='queued' else 'stop'
        return result

    def submit(self, rid, tid, kind):
        rp,jp,cp = self.paths(rid)
        state = read(rp)
        if state['threadId']!=tid or kind not in ('delete','stop'):
            raise ValueError('Неверный запрос отмены')
        with (self.data/('cancel-'+tid+'.lock')).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            old = read(cp) if cp.exists() else None
            if old and old['status'] in ACTIVE:
                return old
            if old and old['status'] in ('deleted','stopped'):
                return old
            view = self.view(rid)
            if view.get('cancelKind')!=kind:
                raise ValueError(view.get('cancelUnavailable','Состояние запроса изменилось. Обновите панель.'))
            barrier = self.data/('thread-'+tid+'-cancel.json')
            if barrier.exists() and read(barrier).get('requestId')!=rid:
                raise ValueError('В этом чате уже обрабатывается отмена')
            live = self.locate(rid)
            op = dict(requestId=rid,threadId=tid,kind=kind,expected=live,
                operationId=str(uuid.uuid4()),status='requested',createdAt=time.time())
            write(cp,op)
            write(barrier,{'requestId':rid,'operationId':op['operationId']})
            try:
                with (cp.parent/'cancel.log').open('a') as log:
                    subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--run',str(self.root),str(self.data),str(self.home),rid],stdout=log,stderr=log)
            except Exception as error:
                op.update(status='failed',error=str(error));write(cp,op)
                barrier.unlink(missing_ok=True)
                raise
            return op

    def guard(self, rid, operation_id, identity="marker"):
        _,_,cp = self.paths(rid)
        op = read(cp)
        if op['operationId']!=operation_id or op['status']!='working' or time.time()>op.get('expiresAt',0):
            raise ValueError('Команда отмены устарела')
        if identity not in ('marker','unique_title'):
            raise ValueError('Неизвестный способ проверки чата')
        if identity=='unique_title':
            if op.get('kind')!='stop' or not op.get('uiTitle'):
                raise ValueError('Нет подтверждения выбранного чата')
            matches=self.query('state_5.sqlite',
                "select id from threads where coalesce(nullif(trim(name),''),'Без названия')=?",(op['uiTitle'],))
            if matches!=[(op['threadId'],)]:
                raise ValueError('Заголовок чата не уникален или изменился. Откройте нужный запрос в Desktop.')
        if self.locate(rid)!=op['expected']:
            raise ValueError('Запрос уже изменил состояние; нажатие отменено')
        return True

    def run(self, rid):
        rp,jp,cp = self.paths(rid)
        op = read(cp);tid = op['threadId']
        barrier = self.data/('thread-'+tid+'-cancel.json')
        pause = self.data/('thread-'+tid+'-paused.json')
        # Cancellation serializes with UI navigation, never with the long-lived
        # per-thread queue lock. It writes only its own sidecar and pause marker.
        with (self.data/('cancel-'+tid+'.lock')).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if read(cp)['status']!='requested': return
            try:
                spec=importlib.util.spec_from_file_location('cancel_cycle',self.root/'scripts/test-ui-queue-cycle.py')
                cycle=importlib.util.module_from_spec(spec);spec.loader.exec_module(cycle)
                cycle.THREAD=tid;cycle.CODEX_HOME=self.home
                with (self.root/'.local/ui-cycle.lock').open('a') as ui, (self.root/'.local/ui-navigation.lock').open('a') as nav:
                    # Bounded wait; another long-running legacy cycle must not
                    # leave the cancellation request pending forever.
                    deadline=time.monotonic()+20
                    for handle in (ui,nav):
                        while True:
                            try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                            except BlockingIOError:
                                if time.monotonic()>deadline:raise TimeoutError('Desktop занят другой операцией. Повторите отмену.')
                                time.sleep(.2)
                    if self.locate(rid)!=op['expected']:
                        raise ValueError('Запрос изменил состояние. Обновите панель и выберите действие снова.')
                    cycle.open_test_chat()
                    if self.locate(rid)!=op['expected']:
                        raise ValueError('Запрос изменил состояние при открытии чата. Нажатий не было.')
                    journal=read(jp)
                    titles=self.query('state_5.sqlite',"select coalesce(nullif(trim(name),''),'Без названия') from threads where id=?",(tid,))
                    if not titles:raise ValueError('Чат не найден')
                    # Persist before Stop: even an uncertain ACK must never
                    # allow an automatic Resume, including after a restart.
                    if op['kind']=='stop':
                        write(pause,dict(threadId=tid,requestId=rid,reason='Пользователь запросил остановку; автоматический Resume запрещён',time=time.time()))
                    op.update(status='working',uiTitle=titles[0][0],expiresAt=time.time()+18);write(cp,op)
                    values=dict(threadId=tid,requestId=rid,operationId=op['operationId'],
                        marker=journal.get('cancelMarker','[Codex Panel request: '+rid+']'),
                        title=titles[0][0],allowTitleGuard=op['kind']=='stop',expiresAt=op['expiresAt'],
                        guardArgs=[str(self.root),str(self.data),str(self.home),rid,op['operationId']])
                    cycle.preset('delete_queue' if op['kind']=='delete' else 'stop_turn',values)
                    deadline=time.monotonic()+15
                    absent_since=None
                    while time.monotonic()<deadline:
                        live=self.locate(rid)
                        if op['kind']=='delete':
                            if live['kind']=='absent':
                                absent_since=absent_since or time.monotonic()
                                if time.monotonic()-absent_since>=3:
                                    op.update(status='deleted');break
                            elif live['kind'] in ('running','finished'):
                                raise ValueError('Запрос успел начать выполнение. Он не отмечен удалённым; обновите панель.')
                            else:absent_since=None
                        elif live.get('turnId')==op['expected'].get('turnId') and live.get('turnStatus')=='interrupted':
                            op.update(status='stopped');break
                        elif live['kind']=='finished':
                            raise ValueError('Запрос завершился до подтверждения остановки')
                        time.sleep(.25)
                    else:raise TimeoutError('Нет подтверждения отмены в Desktop. Автоматического повтора нет.')
                    op.update(finishedAt=time.time(),error=None);write(cp,op)
            except Exception as error:
                op.update(status='failed',error=str(error),finishedAt=time.time());write(cp,op)
            finally:
                if barrier.exists() and read(barrier).get('operationId')==op['operationId']:
                    barrier.unlink()

if __name__=='__main__':
    mode,root,data,home,rid,*rest=sys.argv[1:]
    service=Service(root,data,home)
    if mode=='--guard':
        try:
            service.guard(rid,rest[0],rest[1] if len(rest)>1 else 'marker');print('OK')
        except Exception as error:
            print(str(error));sys.exit(1)
    elif mode=='--run':service.run(rid)
