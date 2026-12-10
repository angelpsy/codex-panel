"""HTTP v3 wire adapter. Credentials, status codes and JSON stay at this boundary."""
import json
import os
from http.server import BaseHTTPRequestHandler

from panel.adapters.inbound.assets import static_asset
from panel.adapters.inbound.http_v3 import chat_v3, command_v3, snapshot_v3
from panel.adapters.inbound.session_cookie import COOKIE, session_token
from panel.modules.access.application import AccessDenied, AccessReason, SESSION_SECONDS
from panel.entry.api import (ApiProblem, CancelRequest, ClearPending,
                             OpenChat, Reason, RecheckRequest, ReleasePause, RetryPending, SetMode, SetPinned)
from panel.modules.execution.application.execution import SubmitAction


ROUTES = {
    '/api/run': lambda thread, body: SubmitAction(body.get('requestId'), thread, body.get('actionId'), body.get('changeModel', True)),
    '/api/cancel': lambda thread, body: CancelRequest(thread, body.get('requestId'), body.get('kind')),
    '/api/request/recheck': lambda thread, body: RecheckRequest(thread, body.get('requestId')),
    '/api/open': lambda thread, body: OpenChat(thread),
    '/api/mode': lambda thread, body: SetMode(thread, body.get('mode')),
    '/api/pin': lambda thread, body: SetPinned(thread, body.get('pinned')),
    '/api/queue/unpause': lambda thread, body: ReleasePause(thread),
    '/api/queue/retry': lambda thread, body: RetryPending(thread),
    '/api/queue/clear': lambda thread, body: ClearPending(thread),
}
STATUS = {
    Reason.INVALID_REQUEST: 400,
    Reason.RECORD_NOT_FOUND: 404,
    Reason.CHAT_NOT_FOUND: 404,
    Reason.CONFLICT: 409,
    Reason.DATA_UNAVAILABLE: 503,
    Reason.DESKTOP_COMMAND_FAILED: 503,
    Reason.TIMEOUT: 504,
}
INTERNAL_ERROR = 'Внутренняя ошибка панели. Проверьте журнал на Mac.'


def handler_type(asset_dir, access, api, logger):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data, kind='application/json'):
            body = json.dumps(data, ensure_ascii=False).encode() if kind == 'application/json' else data
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def same_origin(self):
            scheme = 'https' if os.environ.get('PANEL_TLS_CERT') else 'http'
            return self.headers.get('Origin') == scheme + '://' + self.headers.get('Host', '')

        def context(self, *, write=False):
            authorization = self.headers.get('Authorization', '')
            bearer = authorization.removeprefix('Bearer ') if authorization.startswith('Bearer ') else None
            cookie = session_token(self.headers.get('Cookie', ''))
            return access.identify(bearer, cookie, allow_session=not write or self.same_origin())

        def read_json(self, limit):
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size < limit:
                raise ValueError('out of bounds')
            return json.loads(self.rfile.read(size))

        def pair(self):
            if not os.environ.get('PANEL_TLS_CERT') or not self.same_origin():
                return self.reply(403, {'error': 'Сопряжение доступно с HTTPS-страницы панели'})
            try:
                body = self.read_json(1024)
                if not isinstance(body, dict) or not isinstance(body.get('code'), str):
                    raise ValueError('Неверный код')
                token = access.pair(body['code'].strip())
                if not token:
                    return self.reply(403, {'error': 'Код неверен, истёк или исчерпаны попытки. Выполните mise run pair на Mac.'})
                self.send_response(200)
                self.send_header('Set-Cookie', f'{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}')
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
            except (ValueError, TypeError):
                self.reply(400, {'error': 'Неверный запрос сопряжения'})

        def do_GET(self):
            asset = static_asset(asset_dir, self.path)
            if asset is not None:
                return self.reply(200, *asset)
            try:
                context = self.context()
                if self.path == '/api/state':
                    return self.reply(200, snapshot_v3(api.snapshot(context)))
                if self.path.startswith('/api/request/'):
                    prompt = api.request_prompt(context, self.path.removeprefix('/api/request/'))
                    return self.reply(200, {'prompt': prompt})
                if self.path.startswith('/api/chat/'):
                    return self.reply(200, chat_v3(api.chat_details(context, self.path.split('/')[-1])))
                self.reply(404, {'error': 'Не найдено'})
            except AccessDenied:
                self.reply(401, {'error': 'Введите одноразовый код с Mac'})
            except ApiProblem as error:
                self.reply(STATUS[error.reason], {'error': str(error)})
            except Exception:
                logger.exception('GET failed on %s', self.path)
                self.reply(500, {'error': INTERNAL_ERROR})

        def do_POST(self):
            if self.path == '/api/pair':
                return self.pair()
            try:
                context = self.context(write=True)
                try:
                    body = self.read_json(16384)
                except ValueError as error:
                    raise ApiProblem(Reason.INVALID_REQUEST, 'Некорректный JSON или размер запроса') from error
                if not isinstance(body, dict):
                    raise ApiProblem(Reason.INVALID_REQUEST, 'Ожидался JSON-объект')
                thread = body.get('threadId')
                decode = ROUTES.get(self.path)
                if decode is None:
                    api.validate_chat_target(context, thread)
                    return self.reply(404, {'error': 'Не найдено'})
                self.reply(*command_v3(api.execute(context, decode(thread, body))))
            except AccessDenied as error:
                if error.reason == AccessReason.UNTRUSTED_CLIENT:
                    return self.reply(403, {'error': 'Недопустимый источник запроса'})
                self.reply(401, {'error': 'Сопрягите браузер с Mac'})
            except ApiProblem as error:
                self.reply(STATUS[error.reason], {'error': str(error)})
            except Exception:
                logger.exception('POST failed on %s', self.path)
                self.reply(500, {'error': INTERNAL_ERROR})

    return Handler
