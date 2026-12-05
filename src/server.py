"""Local Codex Panel. Standard library only; Codex databases are read-only."""
import fcntl, importlib.util, ipaddress, json, os, secrets, sqlite3, subprocess, sys, threading, time, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / '.local/panel'
DATA.mkdir(parents=True, exist_ok=True)
HOME = Path(os.environ.get('CODEX_HOME', Path.home()/'.codex')).expanduser().resolve()
CLI = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
ORDINARY_CHAT = "archived=0 and source='vscode' and thread_source in ('user','agent_created_thread')"
TERMINAL_RUNS = ('completed', 'failed_restored', 'cancelled', 'completed_group', 'failed_group')
MODES = {
    'extra': ('gpt-6-astra', 'high', 'GPT-6 Astra', 'High', 3),
    'medium': ('gpt-6-astra', 'medium', 'GPT-6 Astra', 'Medium', 2),
    'light': ('gpt-6.2-sol', 'medium', 'GPT-6.2 Sol', 'Medium', 2),
}

def cancel_service():
    spec=importlib.util.spec_from_file_location('panel_cancellation',Path(__file__).resolve().with_name('cancellation.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.Service(ROOT,DATA,HOME)


def readiness():
    path=Path.home()/'.hammerspoon/codex-panel-health.json'
    try:
        report=json.loads(path.read_text())
        timestamp=report['time']
        if type(timestamp) not in (int,float) or report.get('version')!=1:
            raise ValueError('Invalid health report')
        age=time.time()-timestamp
        if not 0 <= age <= 15:
            return {'ready':False,'code':'stale','message':'Hammerspoon не отвечает','checkedAt':timestamp}
        if report.get('error'):
            return {'ready':False,'code':'probe_error','message':'Ошибка проверки Hammerspoon','checkedAt':timestamp}
        checks=[
            ('adapterReady',True,'adapter','Модуль Hammerspoon требует Reload Config'),
            ('desktopRunning',True,'desktop','Desktop закрыт'),
            ('accessibility',True,'accessibility','Нет разрешения Accessibility'),
            ('windowAvailable',True,'window','Окно Codex недоступно'),
            ('secureInput',False,'secure_input','Защищённый ввод блокирует управление'),
            ('modifiersHeld',False,'modifiers','Ожидаем отпускания клавиш'),
        ]
        for field,expected,code,message in checks:
            if type(report.get(field)) is not bool:
                raise ValueError('Incomplete health report')
            if report[field]!=expected:
                return {'ready':False,'code':code,'message':message,'checkedAt':timestamp}
        return {'ready':True,'code':'ready','message':'Desktop и Hammerspoon готовы','checkedAt':timestamp}
    except FileNotFoundError:
        return {'ready':False,'code':'missing','message':'Нет отчёта Hammerspoon · выполните Reload Config'}
    except (OSError,ValueError,KeyError,TypeError):
        return {'ready':False,'code':'unavailable','message':'Состояние Hammerspoon недоступно'}

def change_mode(tid, mode):
    model, effort, label, effort_label, level = MODES[mode]
    spec = importlib.util.spec_from_file_location('mode_cycle', ROOT/'scripts/test-ui-queue-cycle.py')
    cycle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cycle)
    cycle.THREAD = tid
    with (ROOT/'.local/ui-cycle.lock').open('a') as lock, (ROOT/'.local/ui-navigation.lock').open('a') as navigation:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(navigation, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (DATA/('thread-'+tid+'-cancel.json')).exists():
            raise ValueError('Дождитесь завершения отмены запроса')
        cycle.open_test_chat()
        # The existing adapter accepts explicit model/effort values via restore.
        cycle.preset('restore', {'model': label, 'effort': effort_label, 'level': level})
        cycle.wait_settings((model, effort))
        atomic(DATA/('thread-'+tid+'-manual-mode.json'), {
            'revision':str(uuid.uuid4()), 'model':model, 'effort':effort,
            'ui':{'model':label, 'effort':effort_label, 'level':level}})

class DataUnavailable(sqlite3.OperationalError):
    def __init__(self, database, cause):
        self.database=database
        self.path=str(HOME/database)
        self.cause=str(cause)
        super().__init__('Данные Codex временно недоступны: '+database)


def query(db, sql, args=()):
    for attempt in range(2):
        try:
            with sqlite3.connect((HOME/db).as_uri()+'?mode=ro', uri=True, timeout=.4) as c:
                c.row_factory=sqlite3.Row
                return [dict(r) for r in c.execute(sql,args)]
        except sqlite3.OperationalError as error:
            if attempt:raise DataUnavailable(db,error) from error
            time.sleep(.1)


def check_databases():
    for name,table in [('state_5.sqlite','threads'),('thread_history_1.sqlite','thread_turns'),('queue_1.sqlite','queued_items')]:
        query(name,'select 1 from '+table+' limit 0')


def actions():
    execution = json.loads((ROOT/'config/execution.json').read_text())
    return [dict(action, model=execution['model'], effort=execution['effort'], execution=execution)
            for action in json.loads((ROOT/'config/actions.json').read_text())]

def pinned_chats():
    path=DATA/'pinned-chats.json'
    return json.loads(path.read_text()) if path.exists() else []

def set_pinned(tid, pinned):
    if type(pinned) is not bool:
        raise ValueError('Неверное значение закрепления')
    if pinned:
        chat(tid)
    ids=pinned_chats()
    if pinned and tid in ids:
        return
    ids=[item for item in ids if item!=tid]
    if pinned:
        if ids:
            placeholders=','.join('?' for _ in ids)
            available=query('state_5.sqlite','select id from threads where '+ORDINARY_CHAT+' and id in ('+placeholders+')',ids)
            valid={row['id'] for row in available}
            ids=[item for item in ids if item in valid]
        if len(ids)>=5:
            raise ValueError('Можно закрепить не больше пяти чатов')
        ids.insert(0,tid)
    atomic(DATA/'pinned-chats.json',ids)

def chat(tid):
    rows=query('state_5.sqlite',"select id,coalesce(nullif(trim(name),''),'Без названия') as title,model,reasoning_effort from threads where id=? and "+ORDINARY_CHAT,(tid,))
    if not rows: raise ValueError('Чат не найден')
    r=rows[0]
    # Desktop may retain stale inProgress rows; the latest turn supersedes them.
    busy=query('thread_history_1.sqlite',"select turn_id from (select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1) where status='inProgress'",(tid,))
    queued=query('queue_1.sqlite','select id from queued_items where thread_id=?',(tid,))
    r['status']='busy' if busy or queued else 'idle'
    r['pinned']=tid in pinned_chats()
    r['queuePaused']=(DATA/('thread-'+tid+'-paused.json')).exists()
    return r

def recent_chats():
    pins=pinned_chats()
    priority=''
    if pins:
        priority='case id '+ ' '.join('when ? then '+str(index) for index in range(len(pins)))+' else '+str(len(pins))+' end,'
    ids=query('state_5.sqlite', 'select id from threads where '+ORDINARY_CHAT+
              ' order by '+priority+' coalesce(nullif(recency_at_ms,0),nullif(recency_at,0)*1000,updated_at*1000) desc,id limit 5',pins)
    return [chat(r['id']) for r in ids]

def atomic(path,value):
    tmp=path.with_name(path.name+'.'+str(uuid.uuid4())+'.tmp'); tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)); tmp.replace(path)

def manage_pending(tid, clear=False):
    with (DATA/('thread-' + tid + '.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if clear:
                raise ValueError('Очередь сейчас обрабатывается. Очистка доступна после остановки обработчика.')
            return {'started': False, 'message': 'Обработчик очереди уже работает'}
        pending=[]
        for path in DATA.glob('*/request.json'):
            state=json.loads(path.read_text())
            if state['threadId']==tid and state['status']=='waiting_for_chat' and not (path.parent/'ui-cycle.json').exists():
                pending.append((path,state))
        if clear:
            for path,state in pending:
                state.update(status='cancelled',error=None,cancelReason='Removed from panel queue by user')
                atomic(path,state)
            return {'cancelled':len(pending)}
        if not pending:
            return {'started':False,'message':'Нет ожидающих запросов панели'}
        pending.sort(key=lambda item:item[1].get('createdAt',item[0].stat().st_ctime))
        path=pending[0][0]
        with (path.parent/'worker.log').open('a') as log:
            subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',str(path)],stdout=log,stderr=log)
        return {'started':True}

def worker(path, resume=False):
    with (path.parent/'worker.lock').open('a') as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: return
        run_worker(path, resume)

def run_worker(path, resume=False):
    state=json.loads(path.read_text())
    spec=importlib.util.spec_from_file_location('cycle',ROOT/'scripts/test-ui-queue-cycle.py')
    cycle=importlib.util.module_from_spec(spec);spec.loader.exec_module(cycle)
    cycle.THREAD=state['threadId'];cycle.RUNTIME=path.parent
    if not resume:
        batch_spec = importlib.util.spec_from_file_location('desktop_queue', ROOT/'src/desktop_queue.py')
        batch = importlib.util.module_from_spec(batch_spec)
        batch_spec.loader.exec_module(batch)
        with (DATA/('thread-' + state['threadId'] + '.lock')).open('a') as thread_lock:
            fcntl.flock(thread_lock, fcntl.LOCK_EX)
            try:
                batch.run(ROOT, DATA, state['threadId'], cycle, CLI)
            except Exception as error:
                current = json.loads(path.read_text())
                if current['status'] == 'waiting_for_chat':
                    current.update(status='needs_attention', error=str(error))
                    atomic(path, current)
                print('Desktop queue stopped:', error, flush=True)
        return
    original_wait = cycle.wait_turn
    cycle.wait_turn = lambda prompt, after, **kwargs: original_wait(prompt, after, timeout=3600, **kwargs)
    try:
        execution = state.get('action', {}).get('execution')
        if execution:
            cycle.configure_execution(execution)
        with (ROOT/'.local/ui-cycle.lock').open('a') as ui_lock:
            fcntl.flock(ui_lock, fcntl.LOCK_EX)
            navigation = (ROOT/'.local/ui-navigation.lock').open('a')
            fcntl.flock(navigation, fcntl.LOCK_EX)
            def observe_turn(prompt, after, **kwargs):
                fcntl.flock(navigation, fcntl.LOCK_UN)
                try:
                    return original_wait(prompt, after, timeout=3600, **kwargs)
                finally:
                    fcntl.flock(navigation, fcntl.LOCK_EX)
            cycle.wait_turn = observe_turn
            cycle.resume_existing()
    except BaseException as e:
        journal=path.parent/'ui-cycle.json'
        phase=json.loads(journal.read_text()).get('phase') if journal.exists() else None
        state.update(status=phase if phase in TERMINAL_RUNS else 'needs_attention',error=str(e));atomic(path,state)
    else:
        state.update(status='completed');atomic(path,state)
    finally:
        if 'navigation' in locals():
            navigation.close()

if len(sys.argv)>1 and sys.argv[1] in ('--worker','--resume-worker'):
    worker(Path(sys.argv[2]),resume=sys.argv[1]=='--resume-worker');sys.exit()

TOKEN_PATH=DATA/'token'
if not TOKEN_PATH.exists():
    fd=os.open(TOKEN_PATH,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:f.write(secrets.token_urlsafe(32))
TOKEN=TOKEN_PATH.read_text().strip()
LOCK=threading.Lock()
PROCESS=None

RECONCILE_LOCK = threading.Lock()

def removed_queue_request(journal):
    tid=journal['threadId']
    if query('queue_1.sqlite','select id from queued_items where thread_id=?',(tid,)):
        return False
    if query('thread_history_1.sqlite',"select turn_id from (select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1) where status='inProgress'",(tid,)):
        return False
    for row in query('thread_history_1.sqlite','select item_json from thread_items where thread_id=?',(tid,)):
        item=json.loads(row['item_json'])
        if item.get('type')=='userMessage' and any(part.get('type')=='text' and part.get('text')==journal['prompt'] for part in item.get('content',[])):
            return False
    return True

def reconcile_removed_request(path):
    # A missing queue row may briefly precede history ingestion. Require two
    # consistent observations at least ten seconds apart, with no worker active.
    with RECONCILE_LOCK, (ROOT/'.local/ui-cycle.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        request=json.loads(path.read_text());jp=path.parent/'ui-cycle.json'
        if not jp.exists(): return
        journal=json.loads(jp.read_text())
        if request.get('status')!='needs_attention' or journal.get('phase')!='needs_attention' or journal.get('stoppedAtPhase')!='queued': return
        if not journal.get('queueId') or not journal.get('prompt') or journal.get('threadId')!=request.get('threadId'): return
        if not removed_queue_request(journal):
            if 'queueAbsentSince' in request:
                request.pop('queueAbsentSince');atomic(path,request)
            return
        now=time.time()
        if 'queueAbsentSince' not in request:
            request['queueAbsentSince']=now;atomic(path,request);return
        if now-request['queueAbsentSince']<10:return
        before=path.parent/'removed-queue-before.json'
        if not before.exists():atomic(before,{'request':request,'journal':journal})
        journal.update(phase='cancelled',error=None,cancelReason='Queue message removed before execution',reconciledAt=now)
        request.update(status='cancelled',error=None)
        atomic(jp,journal);atomic(path,request)


def reconcile_desktop_request(path):
    request=json.loads(path.read_text())
    jp=path.parent/'ui-cycle.json'
    if request.get('status')!='needs_attention' or not jp.exists():
        return
    journal=json.loads(jp.read_text())
    if not journal.get('batchMode') or not journal.get('queueId'):
        return
    tid=request['threadId']
    with (DATA/('thread-'+tid+'.lock')).open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        rows=query('queue_1.sqlite','select id from queued_items where thread_id=? and id=?',(tid,journal['queueId']))
        if rows:
            request.pop('queueAbsentSince',None)
            request['desktopStatus']='queued'
            atomic(path,request)
            return
        matches=set()
        for row in query('thread_history_1.sqlite',
                         'select turn_id,item_json from thread_items where thread_id=? and rollout_ordinal>?',
                         (tid,journal['afterOrdinal'])):
            item=json.loads(row['item_json'])
            if item.get('type')=='userMessage' and any(part.get('type')=='text' and part.get('text')==journal['prompt'] for part in item.get('content',[])):
                matches.add(row['turn_id'])
        if len(matches)>1:
            return
        if matches:
            turn=next(iter(matches))
            rows=query('thread_history_1.sqlite','select status from thread_turns where thread_id=? and turn_id=?',(tid,turn))
            request.pop('queueAbsentSince',None)
            if not rows or rows[0]['status']=='inProgress':
                request['desktopStatus']='running'
                atomic(path,request)
                return
            outcome=rows[0]['status']
            if outcome not in ('completed','failed','interrupted'):
                return
            phase='completed_group' if outcome=='completed' else 'failed_group'
            journal.update(turnId=turn,turnStatus=outcome)
        else:
            now=time.time()
            if 'queueAbsentSince' not in request:
                request['queueAbsentSince']=now
                atomic(path,request)
                return
            if now-request['queueAbsentSince']<10:
                return
            phase='cancelled'
            journal['cancelReason']='Removed from Desktop queue before execution'
        backup=path.parent/'before-desktop-reconcile.json'
        if not backup.exists():atomic(backup,{'request':request,'journal':json.loads(jp.read_text())})
        journal.update(phase=phase,error=None,reconciledAt=time.time())
        request.update(status=phase,error=None,desktopStatus=phase)
        atomic(jp,journal)
        atomic(path,request)


def runs():
    result=[]
    cancellation=cancel_service()
    for p in sorted(DATA.glob('*/request.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            reconcile_removed_request(p)
            reconcile_desktop_request(p)
            s=json.loads(p.read_text());j=p.parent/'ui-cycle.json'
            execution = s.get('action', {}).get('execution')
            s['executionTarget'] = [execution['model'], execution['effort']] if execution else None
            if not s.get('chatTitle'):
                titles=query('state_5.sqlite',"select coalesce(nullif(trim(name),''),'Без названия') as title from threads where id=?",(s['threadId'],))
                s['chatTitle']=titles[0]['title'] if titles else 'Чат недоступен'
            if j.exists():
                journal=json.loads(j.read_text());s['phase']=journal['phase'];s['error']=journal.get('error',s.get('error'))
                s['executionTarget']=journal.get('target')
                # Recover old worker records that marked a safely restored failure as unresolved.
                s['canResume'] = not journal.get('batchMode') and s['status']=='needs_attention' and journal['phase']=='needs_attention' and journal.get('stoppedAtPhase')=='queued' and bool(journal.get('queueId'))
                if journal['phase'] in TERMINAL_RUNS:
                    s['status']=journal['phase']
                    s['turnStatus']=journal.get('turnStatus')
                elif s.get('desktopStatus') in ('queued','running'):
                    s['phase']='desktop_queued' if s['desktopStatus']=='queued' else 'running'
                    s['status']=s['phase']
                    s['error']=None
            try:
                if s['status'] not in TERMINAL_RUNS or (p.parent/'cancel.json').exists():
                    s.update(cancellation.view(s['requestId']))
            except (OSError,ValueError,KeyError,sqlite3.Error):
                s['cancelUnavailable']='Состояние отмены пока недоступно'
            operation=s.get('cancelOperation') or {}
            if operation.get('status')=='deleted':
                s.update(status='cancelled',phase='cancelled',error=None,canResume=False)
            elif operation.get('status')=='stopped':
                s.update(status='failed_group',phase='failed_group',turnStatus='interrupted',error=None,canResume=False)
            if s.get('threadId') and (DATA/('thread-'+s['threadId']+'-paused.json')).exists():
                s['queuePaused']=True
                s['canResume']=False
            result.append(s)
        except (OSError,ValueError,KeyError) as error:
            result.append({'requestId':p.parent.name,'status':'needs_attention','chatTitle':'Журнал запроса недоступен',
                'error':'Не удалось прочитать '+str(p)+': '+str(error)})

    return result

STATE_LOCK=threading.Lock()
LAST_GOOD=None
LAST_DATABASE_ERROR=None
RECOVERY_STOP=threading.Event()
RECOVERY_CHILDREN={}


def panel_state():
    global LAST_GOOD,LAST_DATABASE_ERROR
    with STATE_LOCK:
        try:
            check_databases()
            snapshot={'apiVersion':2,'chats':recent_chats(),'actions':actions(),'runs':runs(),
                'connected':True,'dataReady':True,'readiness':readiness(),'lastUpdatedAt':time.time()}
            LAST_GOOD=snapshot
            if LAST_DATABASE_ERROR:
                print('Codex databases available again',flush=True)
                LAST_DATABASE_ERROR=None
            return snapshot
        except DataUnavailable as error:
            detail={'database':error.database,'path':error.path,'detail':error.cause}
            if detail!=LAST_DATABASE_ERROR:
                print('Waiting for Codex data: '+json.dumps(detail,ensure_ascii=False),flush=True)
                LAST_DATABASE_ERROR=detail
            previous=LAST_GOOD or {'chats':[],'actions':actions(),'runs':[],'lastUpdatedAt':None}
            return dict(previous,apiVersion=2,connected=True,dataReady=False,
                dataError=detail,retryAfterSeconds=5,
                readiness={'ready':False,'code':'codex_data_unavailable',
                    'message':'Панель работает · ждём данные Codex · повтор через 5 с'})


def recovery_tick():
    # Database reads are a prerequisite for interpreting any old delivery log.
    check_databases()
    spec=importlib.util.spec_from_file_location('panel_recovery',Path(__file__).resolve().with_name('recovery.py'))
    recovery=importlib.util.module_from_spec(spec);spec.loader.exec_module(recovery)
    with LOCK:
        recovery.repair(DATA,atomic)
        if not readiness()['ready']:return
        for path in DATA.glob('*/request.json'):
            try:
                state=json.loads(path.read_text());tid=state['threadId']
                if state['status']!='waiting_for_chat' or (path.parent/'ui-cycle.json').exists():continue
                if any((DATA/('thread-'+tid+suffix)).exists() for suffix in ('-paused.json','-cancel.json')):continue
                previous=RECOVERY_CHILDREN.get(str(path))
                if previous is not None:continue  # One recovery dispatch; unresolved deliveries require explicit retry.
                with recovery.available(DATA/('thread-'+tid+'.lock')) as tf, recovery.available(path.parent/'worker.lock') as wf:
                    if not tf or not wf:continue
                    with (path.parent/'worker.log').open('a') as log:
                        RECOVERY_CHILDREN[str(path)]=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',str(path)],stdout=log,stderr=log)
            except (OSError,ValueError,KeyError) as error:
                print('Recovery skipped '+str(path)+': '+str(error),flush=True)


def recovery_loop():
    while not RECOVERY_STOP.is_set():
        try:recovery_tick()
        except DataUnavailable:pass  # /api/state reports the specific dependency.
        except Exception as error:print('Recovery check: '+str(error),flush=True)
        RECOVERY_STOP.wait(5)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,data,kind='application/json'):
        body=json.dumps(data,ensure_ascii=False).encode() if kind=='application/json' else data
        self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def authorized(self):
        import pairing
        return (secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+TOKEN)
                or pairing.authorized(DATA, self.headers.get('Cookie','')))

    def same_origin(self):
        scheme = 'https' if os.environ.get('PANEL_TLS_CERT') else 'http'
        return self.headers.get('Origin') == scheme+'://'+self.headers.get('Host','')

    def pair(self):
        import pairing
        if not os.environ.get('PANEL_TLS_CERT') or not self.same_origin():
            return self.reply(403, {'error':'Сопряжение доступно с HTTPS-страницы панели'})
        try:
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size < 1024: raise ValueError('Неверный запрос')
            code = json.loads(self.rfile.read(size)).get('code','')
            if not isinstance(code,str): raise ValueError('Неверный код')
            token = pairing.redeem(DATA,code.strip())
            if not token: return self.reply(403,{'error':'Код неверен, истёк или исчерпаны попытки. Выполните mise run pair на Mac.'})
            self.send_response(200)
            self.send_header('Set-Cookie',f'{pairing.COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={pairing.SESSION_SECONDS}')
            self.send_header('Content-Type','application/json')
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        except (ValueError,TypeError):
            self.reply(400,{'error':'Неверный запрос сопряжения'})
    def do_GET(self):
        if self.path=='/':return self.reply(200,(ROOT/'src/web/index.html').read_bytes(),'text/html; charset=utf-8')
        if not self.authorized():return self.reply(401,{'error':'Введите одноразовый код с Mac'})
        try:
            if self.path=='/api/state':
                return self.reply(200,panel_state())
            if self.path.startswith('/api/chat/'):
                return self.reply(200,chat(str(uuid.UUID(self.path.split('/')[-1]))))
            self.reply(404,{'error':'Не найдено'})
        except Exception as e:self.reply(503,{'error':str(e)})
    def do_POST(self):
        global PROCESS
        if self.path=='/api/pair':return self.pair()
        if not secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+TOKEN) and not self.same_origin():
            return self.reply(403,{'error':'Недопустимый источник запроса'})
        if not self.authorized():return self.reply(401,{'error':'Сопрягите браузер с Mac'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<16384:raise ValueError('Неверный размер запроса')
            body=json.loads(self.rfile.read(n));tid=str(uuid.UUID(body['threadId']))
            check_databases()
            with LOCK:
                if self.path=='/api/queue/unpause':
                    with (DATA/('thread-'+tid+'.lock')).open('a') as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        if chat(tid)['status']!='idle' or (DATA/('thread-'+tid+'-cancel.json')).exists():
                            raise ValueError('Сначала удалите или завершите оставшиеся запросы Desktop.')
                        for request_path in DATA.glob('*/request.json'):
                            request=json.loads(request_path.read_text())
                            if request['threadId']==tid and request['status']=='waiting_for_chat':
                                raise ValueError('Сначала очистите ожидающие запросы панели.')
                        (DATA/('thread-'+tid+'-paused.json')).unlink(missing_ok=True)
                    return self.reply(200,{'ok':True})
                if self.path=='/api/cancel':
                    chat(tid)
                    rid=str(uuid.UUID(body['requestId']))
                    operation=cancel_service().submit(rid,tid,body.get('kind'))
                    return self.reply(202,{'requestId':rid,'operation':operation})
                if self.path=='/api/pin':
                    set_pinned(tid,body.get('pinned'))
                    return self.reply(200,{'ok':True})
                if self.path in ('/api/queue/retry','/api/queue/clear'):
                    chat(tid)
                    return self.reply(200,manage_pending(tid,clear=self.path.endswith('/clear')))
                if self.path=='/api/mode':
                    if body.get('mode') not in MODES:
                        raise ValueError('Неизвестный режим')
                    chat(tid)
                    change_mode(tid, body['mode'])
                    return self.reply(200, {'ok': True})
                if self.path=='/api/resume':
                    rid=str(uuid.UUID(body['requestId']));path=DATA/rid/'request.json'
                    existing=next((r for r in runs() if r['requestId']==rid),None)
                    if not existing or existing['threadId']!=tid or not existing.get('canResume'):
                        raise ValueError('This request cannot be resumed')
                    if any(r['requestId']!=rid and r['status']=='running' for r in runs()):
                        raise ValueError('Another request requires attention')
                    state=json.loads(path.read_text());state.update(status='running',error=None);atomic(path,state)
                    with (path.parent/'worker.log').open('a') as log:
                        try: PROCESS=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--resume-worker',str(path)],stdout=log,stderr=log)
                        except Exception as e:
                            state.update(status='needs_attention',error=str(e));atomic(path,state);raise
                    return self.reply(202,{'requestId':rid})
                if self.path=='/api/open':
                    chat(tid)
                    with (ROOT/'.local/ui-navigation.lock').open('a') as navigation:
                        try: fcntl.flock(navigation, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError: raise ValueError('Переключаем настройки Desktop. Повторите через несколько секунд.')
                        subprocess.run(['/usr/bin/open','codex://threads/'+tid],check=True,timeout=10)
                    return self.reply(200,{'ok':True})
                if self.path!='/api/run':return self.reply(404,{'error':'Не найдено'})
                rid=str(uuid.UUID(body['requestId']));path=DATA/rid/'request.json'
                if path.exists():
                    old=json.loads(path.read_text())
                    if old['threadId']!=tid or old['actionId']!=body['actionId']:raise ValueError('requestId уже использован')
                    return self.reply(200,{'requestId':rid})
                c=chat(tid)
                if (DATA/('thread-'+tid+'-paused.json')).exists():
                    raise ValueError('Очередь намеренно приостановлена. Удалите оставшиеся запросы или продолжите их в Desktop; автоматический Resume отключён.')
                a=next(a for a in actions() if a['id']==body['actionId'])
                prompt_path=(ROOT/'config/prompts'/a['prompt']).resolve()
                if prompt_path.parent!=(ROOT/'config/prompts').resolve():raise ValueError('Недопустимый путь промпта')
                state={'requestId':rid,'threadId':tid,'chatTitle':c['title'],'actionId':a['id'],'status':'waiting_for_chat','createdAt':time.time(),'prompt':prompt_path.read_text(),'action':a}
                path.parent.mkdir();atomic(path,state)
                with (path.parent/'worker.log').open('w') as log:
                    try:PROCESS=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',str(path)],stdout=log,stderr=log)
                    except Exception as e:
                        state.update(status='needs_attention',error=str(e));atomic(path,state);raise
                self.reply(202,{'requestId':rid})
        except Exception as e:self.reply(409,{'error':str(e)})

def startup_links(host, port):
    if os.environ.get('PANEL_TLS_CERT'):
        names=json.loads(os.environ['PANEL_TLS_NAMES'])
        addresses=names if host in ('0.0.0.0','::') else [host]
        return [('На этом Mac' if name in ('localhost','127.0.0.1','::1') else 'В сети',
                 'https://'+('['+name+']' if ':' in name else name)+':'+str(port)+'/')
                for name in addresses]

    if host != '0.0.0.0':
        return [("Codex Panel", f'http://{host}:{port}/#'+TOKEN)]
    links=[("На этом Mac", f'http://127.0.0.1:{port}/#'+TOKEN)]
    try:
        output=subprocess.run(['/sbin/ifconfig'],check=True,capture_output=True,text=True,timeout=5).stdout
        interface=''
        seen=set()
        for line in output.splitlines():
            if line and not line[0].isspace():
                interface=line.split(':',1)[0]
            fields=line.split()
            if len(fields)>1 and fields[0]=='inet':
                address=ipaddress.IPv4Address(fields[1])
                if not (address.is_loopback or address.is_link_local or address.is_unspecified) and address not in seen:
                    seen.add(address)
                    links.append((f'В сети ({interface})',f'http://{address}:{port}/#'+TOKEN))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return links

if __name__=='__main__':
    lock=(DATA/'server.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    host=os.environ.get('PANEL_HOST','127.0.0.1');port=int(os.environ.get('PANEL_PORT','8765'))
    server=ThreadingHTTPServer((host,port),Handler)
    if os.environ.get('PANEL_TLS_CERT') or os.environ.get('PANEL_TLS_KEY'):
        from panel_tls import context
        server.socket=context(os.environ['PANEL_TLS_CERT'],os.environ['PANEL_TLS_KEY']).wrap_socket(server.socket,server_side=True)
    links=startup_links(host,port)
    for label,url in links:
        print(f'{label}: {url}',flush=True)
    if host=='0.0.0.0' and len(links)==1:
        print('Сетевой IPv4 не найден. Для телефона укажите IP Mac вместо 127.0.0.1 в ссылке выше.',flush=True)
    print('Codex data directory: '+str(HOME),flush=True)
    threading.Thread(target=recovery_loop,name='panel-recovery',daemon=True).start()
    try:server.serve_forever()
    finally:RECOVERY_STOP.set();server.server_close()
