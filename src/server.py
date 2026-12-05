"""Local Codex Panel. Standard library only; Codex databases are read-only."""
import fcntl, ipaddress, json, logging, os, secrets, sqlite3, subprocess, sys, threading, time, uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import cancellation
import codex_data
import desktop_queue
import pairing
import recovery
from desktop import DesktopClient, DesktopError, codex_home
from request_state import (
    ATTENTION, TERMINAL as TERMINAL_RUNS, WAITING, apply_cancellation_view,
    apply_delivery_view, delivery_path, is_unsent, read, save_delivery, write as atomic,
)

LOGGER = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / '.local/panel'
HOME = codex_home()
CLI = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
ORDINARY_CHAT = "archived=0 and source='vscode' and thread_source in ('user','agent_created_thread')"
MODE_VALUES = {
    'extra': ('gpt-6-astra', 'high', 'GPT-6 Astra', 'High', 3),
    'medium': ('gpt-6-astra', 'medium', 'GPT-6 Astra', 'Medium', 2),
    'light': ('gpt-6.2-sol', 'medium', 'GPT-6.2 Sol', 'Medium', 2),
}

MODE_DISPLAY = {
    'extra': ('◆', 'Extra · Astra / High'),
    'medium': ('◐', 'Средний · Astra / Medium'),
    'light': ('ϟ', 'Light · Sol 6.2 / Medium'),
}


def mode_entries():
    return [(key, *MODE_DISPLAY[key], model, effort)
            for key, (model, effort, *_ui) in MODE_VALUES.items()]


def cancel_service():
    return cancellation.Service(ROOT, DATA, HOME)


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
    model, effort, label, effort_label, level = MODE_VALUES[mode]
    cycle = DesktopClient(tid, root=ROOT, home=HOME)
    with (ROOT/'.local/ui-cycle.lock').open('a') as lock, (ROOT/'.local/ui-navigation.lock').open('a') as navigation:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(navigation, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (DATA/('thread-'+tid+'-cancel.json')).exists():
            raise BlockingIOError('Дождитесь завершения отмены запроса')
        cycle.open_chat()
        # The existing adapter accepts explicit model/effort values via restore.
        cycle.preset('restore', {'model': label, 'effort': effort_label, 'level': level})
        cycle.wait_settings((model, effort))
        atomic(DATA/('thread-'+tid+'-manual-mode.json'), {
            'revision':str(uuid.uuid4()), 'model':model, 'effort':effort,
            'ui':{'model':label, 'effort':effort_label, 'level':level}})

class InvalidRequest(ValueError):
    """The caller can correct the request and send it again."""


class RequestConflict(ValueError):
    """The command conflicts with the current panel or Desktop state."""


class ChatNotFound(ValueError):
    """The selected chat is no longer available to the panel."""


class DataUnavailable(sqlite3.OperationalError):
    def __init__(self, database, cause):
        self.database=database
        self.path=str(HOME/database)
        self.cause=str(cause)
        super().__init__('Данные Codex временно недоступны: '+database)


def query(db, sql, args=()):
    for attempt in range(2):
        try:
            return codex_data.query(HOME, db, sql, args, timeout=.4, mappings=True)
        except sqlite3.OperationalError as error:
            if attempt:raise DataUnavailable(db,error) from error
            time.sleep(.1)


def check_databases():
    for name,table in codex_data.DB_TABLES.items():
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
        raise InvalidRequest('Неверное значение закрепления')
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
            raise RequestConflict('Можно закрепить не больше пяти чатов')
        ids.insert(0,tid)
    atomic(DATA/'pinned-chats.json',ids)

def chat(tid):
    rows=query('state_5.sqlite',"select id,coalesce(nullif(trim(name),''),'Без названия') as title,model,reasoning_effort from threads where id=? and "+ORDINARY_CHAT,(tid,))
    if not rows: raise ChatNotFound('Чат не найден')
    r=rows[0]
    # Desktop may retain stale inProgress rows; the latest turn supersedes them.
    busy = codex_data.active_turn(query, tid)
    queued = codex_data.queued_items(query, tid)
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

LOCK = threading.Lock()
WORKERS = {}


def reap_workers():
    # Called under LOCK. The per-chat file lock also covers a worker from an old server.
    for tid, (process, path) in list(WORKERS.items()):
        code = process.poll()
        if code is None:
            continue
        del WORKERS[tid]
        if code != 0:
            LOGGER.error('Queue worker for %s exited with code %s', tid, code)
            with recovery.available(DATA / f'thread-{tid}.lock') as free:
                if free:
                    try:
                        state = read(path)
                        if is_unsent(path, state):
                            state.update(status=ATTENTION, error='Обработчик завершился. Проверьте worker.log.')
                            atomic(path, state)
                    except (OSError, ValueError, KeyError):
                        LOGGER.exception('Cannot record worker exit for request %s', path.parent.name)


def start_worker(tid, path):
    # Caller serializes scheduling and holds the thread lock until registration.
    with (path.parent / 'worker.log').open('a') as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), '--worker', str(path)],
            stdout=log, stderr=log,
        )
    WORKERS[tid] = process, path


def schedule(tid, candidate=None):
    if tid in WORKERS or any(
        (DATA / f'thread-{tid}{suffix}').exists()
        for suffix in ('-paused.json', '-cancel.json')
    ):
        return False
    with recovery.available(DATA / f'thread-{tid}.lock') as free:
        if not free:
            return False
        if candidate is None:
            pending = desktop_queue.requests(DATA, tid)
            if not pending:
                return False
            candidate = pending[0][0]
        path = candidate
        state = read(path)
        if not is_unsent(path, state):
            return False
        try:
            start_worker(tid, path)
        except OSError:
            state.update(status=ATTENTION, error='Не удалось запустить обработчик. Проверьте журнал на Mac.')
            atomic(path, state)
            raise
        return True


def manage_pending(tid, clear=False):
    reap_workers()
    if not clear:
        started = schedule(tid)
        return {'started': started, 'message': '' if started else 'Нет доступных запросов для отправки'}
    with recovery.available(DATA / f'thread-{tid}.lock') as free:
        if not free or tid in WORKERS:
            raise RequestConflict('Очередь сейчас обрабатывается. Очистка доступна после остановки обработчика.')
        pending = [(path, state) for path, state in desktop_queue.requests(DATA, tid)
                   if is_unsent(path, state)]
        for path, state in pending:
            state.update(status='cancelled', error=None, cancelReason='Removed from panel queue by user')
            atomic(path, state)
        return {'cancelled': len(pending)}


def worker(path):
    with recovery.available(path.parent / 'worker.lock') as free:
        if free:
            run_worker(path)

def run_worker(path):
    state=json.loads(path.read_text())
    cycle = DesktopClient(state['threadId'], root=ROOT, home=HOME)
    with (DATA/('thread-' + state['threadId'] + '.lock')).open('a') as thread_lock:
        fcntl.flock(thread_lock, fcntl.LOCK_EX)
        try:
            desktop_queue.run(ROOT, DATA, state['threadId'], cycle, CLI)
        except Exception as error:
            current = json.loads(path.read_text())
            if is_unsent(path, current):
                current.update(status=ATTENTION, error=str(error))
                atomic(path, current)
            LOGGER.exception('Desktop queue stopped for request %s', path.parent.name)
    return

if __name__=='__main__' and len(sys.argv)>1 and sys.argv[1]=='--worker':
    worker(Path(sys.argv[2]));sys.exit()

TOKEN = ''


def load_token():
    path = DATA / 'token'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'w') as output:
            output.write(secrets.token_urlsafe(32))
    return path.read_text().strip()


def reconcile_desktop_request(path):
    request = read(path)
    jp = delivery_path(path)
    if request.get('status') != ATTENTION or not jp.exists():
        return
    tid = request['threadId']
    with recovery.available(DATA / f'thread-{tid}.lock') as free:
        if not free:
            return
        request, journal = read(path), read(jp)
        if request.get('status') != ATTENTION or not journal.get('queueId') or journal.get('phase') in TERMINAL_RUNS:
            return
        rows = codex_data.queued_items(query, tid, journal['queueId'])
        if rows:
            if request.get('desktopStatus') == 'queued' and 'queueAbsentSince' not in request:
                return
            request.pop('queueAbsentSince',None)
            request['desktopStatus']='queued'
            atomic(path,request)
            return
        matches = codex_data.matching_turns(query, tid, journal['prompt'], journal['afterOrdinal'])
        if len(matches)>1:
            return
        if matches:
            turn=next(iter(matches))
            rows = codex_data.turn_status_rows(query, tid, turn)
            was_absent = request.pop('queueAbsentSince', None) is not None
            if not rows or rows[0]['status']=='inProgress':
                if request.get('desktopStatus') != 'running' or was_absent:
                    request['desktopStatus'] = 'running'
                    atomic(path, request)
                return
            outcome=rows[0]['status']
            if outcome not in codex_data.TURN_FINISHED:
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
        save_delivery(path, request, journal)


RECENT_FINISHED = 10


def runs():
    result = []
    finished = 0
    service = cancel_service()
    for path in sorted(DATA.glob('*/request.json'), key=lambda path: path.stat().st_mtime, reverse=True):
        try:
            state = read(path)
            journal_path = delivery_path(path)
            execution = state.get('action', {}).get('execution')
            state['executionTarget'] = [execution['model'], execution['effort']] if execution else None
            if journal_path.exists():
                apply_delivery_view(state, read(journal_path))
            cancellation_path = path.with_name('cancel.json')
            if cancellation_path.exists():
                state['cancelOperation'] = read(cancellation_path)
                apply_cancellation_view(state)
            if state['status'] in TERMINAL_RUNS:
                if finished >= RECENT_FINISHED:
                    continue
                finished += 1
            else:
                try:
                    state.update(service.view(state['requestId']))
                    apply_cancellation_view(state)
                except (OSError, ValueError, KeyError, sqlite3.Error):
                    state['cancelUnavailable'] = 'Состояние отмены пока недоступно'
            if not state.get('chatTitle'):
                titles = query('state_5.sqlite',
                    "select coalesce(nullif(trim(name),''),'Без названия') as title from threads where id=?",
                    (state['threadId'],))
                state['chatTitle'] = titles[0]['title'] if titles else 'Чат недоступен'
            if (DATA / f"thread-{state.get('threadId')}-paused.json").exists():
                state['queuePaused'] = True
            summary = {key: state[key] for key in (
                'requestId', 'threadId', 'chatTitle', 'actionId', 'status', 'phase',
                'error', 'executionTarget', 'turnStatus', 'createdAt', 'cancelOperation',
                'cancelKind', 'cancelUnavailable', 'queuePaused',
            ) if key in state}
            summary['action'] = {'label': state.get('action', {}).get('label', state.get('actionId'))}
            summary['hasPrompt'] = bool(state.get('prompt'))
            summary['terminal'] = state['status'] in TERMINAL_RUNS
            result.append(summary)
        except DataUnavailable:
            raise
        except (OSError, ValueError, KeyError):
            LOGGER.exception('Cannot read request journal %s', path.parent.name)
            result.append({'requestId': path.parent.name, 'status': ATTENTION,
                           'chatTitle': 'Журнал запроса недоступен',
                           'error': 'Не удалось прочитать журнал на Mac'})
    return result


STATE_LOCK=threading.Lock()
LAST_GOOD=None
LAST_DATABASE_ERROR=None
RECOVERY_STOP=threading.Event()


def panel_state():
    global LAST_GOOD,LAST_DATABASE_ERROR
    with STATE_LOCK:
        try:
            check_databases()
            snapshot={'apiVersion':3,'modes':mode_entries(),'chats':recent_chats(),'actions':actions(),'runs':runs(),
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
            previous=LAST_GOOD or {'chats':[],'actions':actions(),'modes':mode_entries(),'runs':[],'lastUpdatedAt':None}
            return dict(previous,apiVersion=3,connected=True,dataReady=False,
                dataError=detail,retryAfterSeconds=5,
                readiness={'ready':False,'code':'codex_data_unavailable',
                    'message':'Панель работает · ждём данные Codex · повтор через 5 с'})


def recovery_tick():
    with LOCK:
        reap_workers()
    check_databases()
    recovery.repair(DATA, atomic)
    pending = {}
    for path, state in desktop_queue.requests(DATA):
        pending.setdefault(state['threadId'], path)
        try:
            reconcile_desktop_request(path)
        except (OSError, ValueError, KeyError):
            LOGGER.exception('Cannot reconcile request %s', path.parent.name)
    if not readiness()['ready']:
        return
    with LOCK:
        for tid, path in pending.items():
            try:
                # Re-read after repair and competing API commands.
                schedule(tid, path)
            except (OSError, ValueError, KeyError):
                LOGGER.exception('Recovery could not schedule request %s', path.parent.name)


def recovery_loop():
    while not RECOVERY_STOP.is_set():
        try:recovery_tick()
        except DataUnavailable:pass  # /api/state reports the specific dependency.
        except Exception:LOGGER.exception('Recovery check failed')
        RECOVERY_STOP.wait(5)


def request_uuid(body, key):
    value = body.get(key)
    if not isinstance(value, str):
        raise InvalidRequest(f'Некорректное поле {key}')
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise InvalidRequest(f'Некорректное поле {key}') from error


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,data,kind='application/json'):
        body=json.dumps(data,ensure_ascii=False).encode() if kind=='application/json' else data
        self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def authorized(self):
        return (self.has_bearer()
                or pairing.authorized(DATA, self.headers.get('Cookie','')))

    def has_bearer(self):
        supplied = self.headers.get('Authorization', '').encode('utf-8')
        return bool(TOKEN) and secrets.compare_digest(supplied, ('Bearer ' + TOKEN).encode('utf-8'))

    def same_origin(self):
        scheme = 'https' if os.environ.get('PANEL_TLS_CERT') else 'http'
        return self.headers.get('Origin') == scheme+'://'+self.headers.get('Host','')

    def pair(self):
        if not os.environ.get('PANEL_TLS_CERT') or not self.same_origin():
            return self.reply(403, {'error':'Сопряжение доступно с HTTPS-страницы панели'})
        try:
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size < 1024: raise ValueError('Неверный запрос')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict) or not isinstance(body.get('code'), str):
                raise ValueError('Неверный код')
            code = body['code']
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
        assets = {'/': ('index.html', 'text/html'), '/panel.mjs': ('panel.mjs', 'text/javascript')}
        if self.path in assets:
            name, mime = assets[self.path]
            return self.reply(200, (ROOT / 'src/web' / name).read_bytes(), mime + '; charset=utf-8')
        if not self.authorized():return self.reply(401,{'error':'Введите одноразовый код с Mac'})
        try:
            if self.path=='/api/state':
                return self.reply(200,panel_state())
            if self.path.startswith('/api/request/'):
                request_id = request_uuid({'id': self.path.removeprefix('/api/request/')}, 'id')
                record = read(DATA / request_id / 'request.json')
                return self.reply(200, {'prompt': record.get('prompt', '')})
            if self.path.startswith('/api/chat/'):
                return self.reply(200,chat(request_uuid({'id': self.path.split('/')[-1]}, 'id')))
            self.reply(404,{'error':'Не найдено'})
        except (FileNotFoundError, ChatNotFound):
            self.reply(404, {'error': 'Запрос не найден'})
        except InvalidRequest as error:
            self.reply(400, {'error': str(error)})
        except DataUnavailable as error:
            self.reply(503, {'error': str(error)})
        except Exception:
            LOGGER.exception('GET failed on %s', self.path)
            self.reply(500, {'error': 'Внутренняя ошибка панели. Проверьте журнал на Mac.'})
    def do_POST(self):
        if self.path=='/api/pair':return self.pair()
        if not self.has_bearer() and not self.same_origin():
            return self.reply(403,{'error':'Недопустимый источник запроса'})
        if not self.authorized():return self.reply(401,{'error':'Сопрягите браузер с Mac'})
        tid = rid = None
        try:
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size < 16384:
                    raise ValueError('out of bounds')
                body = json.loads(self.rfile.read(size))
            except ValueError as error:
                raise InvalidRequest('Некорректный JSON или размер запроса') from error
            if not isinstance(body, dict):
                raise InvalidRequest('Ожидался JSON-объект')
            tid = request_uuid(body, 'threadId')
            check_databases()
            if self.path == '/api/mode':
                if not isinstance(body.get('mode'), str) or body['mode'] not in MODE_VALUES:
                    raise InvalidRequest('Неизвестный режим')
                chat(tid)
                change_mode(tid, body['mode'])
                return self.reply(200, {'ok': True})
            if self.path == '/api/open':
                chat(tid)
                with recovery.available(ROOT / '.local/ui-navigation.lock') as free:
                    if not free:
                        raise BlockingIOError('Переключаем настройки Desktop. Повторите через несколько секунд.')
                    subprocess.run(['/usr/bin/open', 'codex://threads/' + tid], check=True, timeout=10)
                return self.reply(200, {'ok': True})
            if self.path == '/api/cancel':
                chat(tid)
                rid = request_uuid(body, 'requestId')
                with LOCK:
                    try:
                        operation = cancel_service().submit(rid, tid, body.get('kind'))
                    except cancellation.CancelConflict as error:
                        raise RequestConflict(str(error)) from error
                return self.reply(202, {'requestId': rid, 'operation': operation})
            with LOCK:
                if self.path=='/api/queue/unpause':
                    reap_workers()
                    if tid in WORKERS:
                        raise BlockingIOError('Дождитесь завершения обработчика очереди')
                    with (DATA/('thread-'+tid+'.lock')).open('a') as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        if chat(tid)['status']!='idle' or (DATA/('thread-'+tid+'-cancel.json')).exists():
                            raise RequestConflict('Сначала удалите или завершите оставшиеся запросы Desktop.')
                        for request_path in DATA.glob('*/request.json'):
                            request=json.loads(request_path.read_text())
                            if request['threadId']==tid and request['status']==WAITING:
                                raise RequestConflict('Сначала очистите ожидающие запросы панели.')
                        (DATA/('thread-'+tid+'-paused.json')).unlink(missing_ok=True)
                    return self.reply(200,{'ok':True})
                if self.path=='/api/pin':
                    set_pinned(tid,body.get('pinned'))
                    return self.reply(200,{'ok':True})
                if self.path in ('/api/queue/retry','/api/queue/clear'):
                    chat(tid)
                    return self.reply(200,manage_pending(tid,clear=self.path.endswith('/clear')))
                if self.path!='/api/run':return self.reply(404,{'error':'Не найдено'})
                rid=request_uuid(body, 'requestId');path=DATA/rid/'request.json'
                if path.exists():
                    old=json.loads(path.read_text())
                    if old['threadId']!=tid or old['actionId']!=body.get('actionId'):raise RequestConflict('requestId уже использован')
                    return self.reply(200,{'requestId':rid})
                c=chat(tid)
                if (DATA/('thread-'+tid+'-paused.json')).exists():
                    raise RequestConflict('Очередь намеренно приостановлена. Удалите оставшиеся запросы или продолжите их в Desktop; автоматический Resume отключён.')
                action_id = body.get('actionId')
                a = next((item for item in actions() if item['id'] == action_id), None)
                if a is None:
                    raise InvalidRequest('Неизвестное действие')
                prompt_path=(ROOT/'config/prompts'/a['prompt']).resolve()
                if prompt_path.parent!=(ROOT/'config/prompts').resolve():raise ValueError('Недопустимый путь промпта')
                state={'requestId':rid,'threadId':tid,'chatTitle':c['title'],'actionId':a['id'],'status':WAITING,'createdAt':time.time(),'prompt':prompt_path.read_text(),'action':a}
                path.parent.mkdir();atomic(path,state)
                reap_workers()
                schedule(tid)
            self.reply(202, {'requestId': rid})
        except DataUnavailable as error:
            self.reply(503, {'error': str(error)})
        except ChatNotFound as error:
            self.reply(404, {'error': str(error)})
        except (BlockingIOError, DesktopError, RequestConflict) as error:
            self.reply(409, {'error': str(error) or 'Desktop занят другой операцией'})
        except (TimeoutError, subprocess.TimeoutExpired) as error:
            self.reply(504, {'error': str(error)})
        except subprocess.CalledProcessError as error:
            LOGGER.warning('Desktop command failed for chat %s: %s', tid, error.returncode)
            self.reply(503, {'error': 'Не удалось выполнить команду Desktop'})
        except InvalidRequest as error:
            self.reply(400, {'error': str(error)})
        except Exception:
            LOGGER.exception('POST failed on %s (chat=%s, request=%s)', self.path, tid, rid)
            self.reply(500, {'error': 'Внутренняя ошибка панели. Проверьте журнал на Mac.'})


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
    DATA.mkdir(parents=True, exist_ok=True)
    lock=(DATA/'server.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    TOKEN = load_token()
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
