#!/usr/bin/env python3
"""Submit a smoke request to the running SQLite panel."""
import json
import os
from pathlib import Path
import ssl
import sys
import time
from urllib.request import Request, urlopen
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
from panel.adapters.outbound.admission import FileCatalog
from panel.adapters.outbound.desktop import DesktopClient
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.settings import Settings
from panel.modules.execution.domain.state import ATTENTION, TERMINAL, terminal_status
from test_chat import test_chat_id


def main():
    settings = Settings.local()
    thread = test_chat_id(settings.root)
    database = SQLiteStore(settings.require_database())
    action = FileCatalog(settings.root).resolve('review-behavior')
    if not action.snapshot.prompt.startswith('Это технический тест очереди Codex Panel. Ревью выполнять не нужно.'):
        raise RuntimeError('The review-behavior action is not configured as a smoke test')

    DesktopClient(thread, root=settings.root, home=settings.codex_home).require_idle()
    with database.snapshot() as tx:
        if tx.chat(thread, 'paused') is not None or tx.pending(thread) or tx.active_session(thread):
            raise RuntimeError('Resolve the existing queue or pause in the dedicated test chat first')
        token = tx.metadata('bearer')
    if not token:
        raise RuntimeError('Start the SQLite panel first')

    ca = settings.root / '.local/tls/rootCA.pem'
    port = int(os.environ.get('PANEL_PORT', '8765'))
    request_id = str(uuid.uuid4())
    payload = json.dumps({'threadId': thread, 'requestId': request_id, 'actionId': 'review-behavior'}).encode()
    request = Request(f'https://127.0.0.1:{port}/api/run', data=payload,
                      headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    print(f'Smoke request: {request_id}', flush=True)
    with urlopen(request, context=ssl.create_default_context(cafile=str(ca)), timeout=10) as response:
        if response.status != 202:
            raise RuntimeError(f'Unexpected admission response: {response.status}')
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with database.snapshot() as tx:
            state = tx.request(request_id)
            journal = tx.delivery(request_id)
            status = terminal_status(state['status'], (journal or {}).get('phase')) if state else None
            active = tx.active_session(thread)
        if status in TERMINAL or status == ATTENTION:
            if status != 'completed':
                raise RuntimeError(f'Smoke request ended with {status}')
            if active is None:
                print('Production SQLite queue cycle completed.')
                return
        time.sleep(1)
    raise TimeoutError('SQLite cycle not confirmed before the deadline')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(f'Stopped: {error}. Inspect mise run diagnose. No automatic resend.') from error
