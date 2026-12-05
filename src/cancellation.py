"""Targeted cancellation. Sidecar state avoids racing the queue worker's journal."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import logging
import time
import uuid

import codex_data
from desktop import DesktopClient
from request_state import ACTIVE_CANCEL as ACTIVE, delivery_path, is_unsent, read, write

class CancelConflict(ValueError):
    """Cancellation no longer matches the request or its current state."""


class Service:
    def __init__(self, root, data, home):
        self.root, self.data, self.home = Path(root), Path(data), Path(home)

    def paths(self, rid):
        rid = str(uuid.UUID(rid))
        directory = self.data / rid
        request = directory / 'request.json'
        return request, delivery_path(request), directory / 'cancel.json'

    def query(self, database, sql, args):
        return codex_data.query(self.home, database, sql, args)

    def locate(self, rid):
        request, jp, _ = self.paths(rid)
        state = read(request)
        if not jp.exists():
            return {'kind':'unsent' if is_unsent(request, state) else 'unknown'}
        journal = read(jp)
        tid = state['threadId']
        if journal.get('threadId') != tid or not journal.get('prompt') or 'afterOrdinal' not in journal:
            return {'kind':'unknown'}
        matches = codex_data.matching_turns(self.query, tid, journal['prompt'], journal['afterOrdinal'])
        queued = bool(journal.get('queueId') and codex_data.queued_items(self.query, tid, journal['queueId']))
        if len(matches)>1 or (matches and queued):
            return {'kind':'unknown'}
        if matches:
            turn = next(iter(matches))
            rows = codex_data.turn_status_rows(self.query, tid, turn)
            outcome = rows[0][0] if rows else None
            latest = codex_data.active_turn(self.query, tid)
            if outcome=='inProgress' and latest==[(turn,)]:
                return {'kind':'running','turnId':turn}
            if outcome in codex_data.TURN_FINISHED:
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
            raise CancelConflict('Неверный запрос отмены')
        with (self.data/('cancel-'+tid+'.lock')).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            old = read(cp) if cp.exists() else None
            if old and old['status'] in ACTIVE:
                return old
            if old and old['status'] in ('deleted','stopped'):
                return old
            view = self.view(rid)
            if view.get('cancelKind')!=kind:
                raise CancelConflict(view.get('cancelUnavailable','Состояние запроса изменилось. Обновите панель.'))
            barrier = self.data/('thread-'+tid+'-cancel.json')
            if barrier.exists() and read(barrier).get('requestId')!=rid:
                raise CancelConflict('В этом чате уже обрабатывается отмена')
            live = self.locate(rid)
            op = dict(requestId=rid,threadId=tid,kind=kind,expected=live,
                operationId=str(uuid.uuid4()),status='requested',createdAt=time.time())
            write(cp,op)
            write(barrier,{'requestId':rid,'operationId':op['operationId']})
            try:
                with (cp.parent/'cancel.log').open('a') as log:
                    subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--run',str(self.root),str(self.data),str(self.home),rid],stdout=log,stderr=log)
            except Exception as error:
                logging.exception('Cancellation failed for request %s', rid)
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
                cycle = DesktopClient(tid, root=self.root, home=self.home)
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
                    cycle.open_chat()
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
                logging.exception('Cancellation failed for request %s', rid)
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
