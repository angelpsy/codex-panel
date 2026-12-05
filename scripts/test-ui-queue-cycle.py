#!/usr/bin/env python3
"""Run the production queue coordinator against the dedicated test chat."""
import fcntl
import json
from pathlib import Path
import shutil
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from desktop import DesktopClient
from test_chat import TEST_CHAT_ID
import desktop_queue


def main():
    desktop = DesktopClient(TEST_CHAT_ID, root=ROOT)
    data = ROOT/'.local/panel'
    data.mkdir(parents=True, exist_ok=True)
    with (ROOT/'.local/panel'/('thread-'+desktop.thread_id+'.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        desktop.require_idle()
        if desktop_queue.requests(data, desktop.thread_id):
            raise RuntimeError('Previous panel request needs attention in .local/panel')
        if (ROOT/'.local/panel'/('thread-'+desktop.thread_id+'-paused.json')).exists():
            raise RuntimeError('Test chat is deliberately paused')
        request_id = str(uuid.uuid4())
        path = data/request_id/'request.json'
        path.parent.mkdir()
        desktop_queue.write(path, {
            'requestId': request_id, 'threadId': desktop.thread_id,
            'status': 'waiting_for_chat', 'actionId': 'smoke-test',
            'chatTitle': 'Codex Panel — проверка подключения',
            'prompt': 'Технический тест Codex Panel. Ответь кратко: PANEL_SMOKE_OK. Не вызывай инструменты.',
            'action': {'execution': json.loads((ROOT/'config/execution.json').read_text())}
        })
        cli = shutil.which('codex') or '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
        desktop_queue.run(ROOT, data, desktop.thread_id, desktop, cli)
        state = desktop_queue.read(path)
        if state['status'] != 'completed':
            raise RuntimeError('Smoke request did not complete: '+state['status'])
        print('Production queue cycle completed. Journal: '+str(path.parent))


if __name__ == '__main__':
    main()
