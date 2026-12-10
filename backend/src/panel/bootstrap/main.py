"""SQLite panel server lifecycle."""
from dataclasses import replace
from contextlib import ExitStack, contextmanager
import fcntl
from http.server import ThreadingHTTPServer
import os
import signal
from pathlib import Path
import threading

from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.adapters.outbound.runtime_status import runtime_directory
from panel.bootstrap.container import build_application
from panel.bootstrap.links import startup_links
from panel.bootstrap.settings import Settings
from panel.adapters.outbound.tls import context


@contextmanager
def startup_leases(data, legacy):
    with ExitStack() as leases:
        lock = leases.enter_context((data / 'server.lock').open('a'))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SystemExit('Codex Panel (SQLite) уже запущена или запускается. Откройте работающую панель.') from error
        legacy.mkdir(parents=True, exist_ok=True)
        lock = leases.enter_context((legacy / 'server.lock').open('a'))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SystemExit('Панель или её обработчик удерживает общую блокировку. '
                             'Для смены хранилища дождитесь завершения работы текущего экземпляра.') from error
        try:
            # An earlier server may have exited while its children are still running.
            paths = [*legacy.glob('thread-*.lock'), *legacy.glob('cancel-*.lock'),
                     *legacy.glob('*/worker.lock')]
            for path in paths:
                child = leases.enter_context(path.open('a'))
                fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise SystemExit('Обработчик JSON ещё работает. Дождитесь его завершения перед запуском SQLite.') from error
        yield


def main(args):
    settings = Settings.local()
    if args and args[0] == '--dev':
        settings = replace(settings, development=True)
        args = args[1:]
    legacy_data = settings.data
    if args and args[0] == '--worker':
        raise SystemExit('JSON workers are retired. SQLite uses the panel runtime.')
    if args and (len(args) != 2 or args[0] != '--sqlite'):
        raise SystemExit('Usage: server.py [--dev] [--sqlite PATH]')
    database = Path(args[1]).resolve() if args else settings.require_database()
    if settings.data.resolve() in database.parents:
        raise SystemExit('SQLite requires a separate data directory')
    if not database.is_file() or database.stat().st_mode & 0o077:
        raise SystemExit('SQLite database must exist and have private permissions')
    with SQLiteStore(database).snapshot() as tx:
        marker = tx.metadata('import')
        if marker is None or marker.get('quarantined') != {}:
            raise SystemExit('SQLite requires a verified import without quarantined records')
    runtime_data = runtime_directory(database).resolve()
    if runtime_data == settings.data.resolve() or settings.data.resolve() in runtime_data.parents:
        raise SystemExit('SQLite requires a separate runtime directory')
    settings = replace(settings, data=runtime_data, database=database)

    settings.data.mkdir(parents=True, exist_ok=True)
    with startup_leases(settings.data, legacy_data):
        application = build_application(settings, publish_runtime=True)
        runtime = application.runtime
        token = application.credentials.initialize()
        host = os.environ.get('PANEL_HOST', '127.0.0.1')
        port = int(os.environ.get('PANEL_PORT', '8765'))
        server = ThreadingHTTPServer((host, port), application.handler)
        stop_requested = threading.Event()

        def shutdown():
            runtime.stop_admitting()
            server.shutdown()

        def stop_server(_signum, _frame):
            if not stop_requested.is_set():
                stop_requested.set()
                threading.Thread(target=shutdown, name='panel-http-stop', daemon=True).start()

        old_term = signal.signal(signal.SIGTERM, stop_server)
        recovery = None
        try:
            if os.environ.get('PANEL_TLS_CERT') or os.environ.get('PANEL_TLS_KEY'):
                tls = context(os.environ['PANEL_TLS_CERT'], os.environ['PANEL_TLS_KEY'])
                server.socket = tls.wrap_socket(server.socket, server_side=True)
            if settings.development:
                print('Dev: тестовые промпты', flush=True)
            links = startup_links(host, port, token, os.environ)
            for label, url in links:
                print(f'{label}: {url}', flush=True)
            if host == '0.0.0.0' and len(links) == 1:
                print('Сетевой IPv4 не найден. Для телефона укажите IP Mac вместо 127.0.0.1 в ссылке выше.', flush=True)
            print('Codex data directory: ' + str(settings.codex_home), flush=True)
            recovery = threading.Thread(target=runtime.recovery_loop, name='panel-recovery', daemon=True)
            recovery.start()
            server.serve_forever()
        finally:
            runtime.stop_admitting()
            server.server_close()
            if recovery:
                recovery.join()
            runtime.join()
            signal.signal(signal.SIGTERM, old_term)
