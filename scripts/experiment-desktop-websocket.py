#!/usr/bin/env python3
"""One-shot Desktop experiment, with automatic rollback unless confirmed."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
APP = '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT'
CONFIRMED = ROOT / 'docs/websocket-experiment.confirmed'

def desktop_pid():
    rows = subprocess.check_output(['ps', '-axo', 'pid=,comm='], text=True)
    return next((int(line.strip().split(None, 1)[0]) for line in rows.splitlines()
                 if line.strip().split(None, 1)[-1] == APP), None)

def stop(pid):
    if desktop_pid() != pid:
        raise RuntimeError('Desktop PID changed; refusing to stop')
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        if desktop_pid() is None:
            return
        time.sleep(0.5)
    raise RuntimeError('Desktop did not exit; no force kill')

def launch(url):
    subprocess.run(['/usr/bin/open', '-a', '/Applications/ChatGPT.app',
                    '--env', 'CODEX_APP_SERVER_USE_LOCAL_DAEMON=0',
                    '--env', 'CODEX_APP_SERVER_WS_URL=' + url], check=True)

pid = int(sys.argv[1])
if CONFIRMED.exists():
    raise SystemExit('Remove previous confirmation before another experiment')
stop(pid)
socket = Path.home() / '.codex/app-server-control/app-server-control.sock'
launch(f'ws+unix://localhost{socket}:/rpc')
print('Launched Desktop with CODEX_APP_SERVER_WS_URL over Unix socket', flush=True)
time.sleep(15)
subprocess.run(['/tmp/codex-panel-probe-venv/bin/python', str(ROOT / 'scripts/probe-app-server.py')])
for _ in range(60):
    if CONFIRMED.exists():
        print('Experiment confirmed; leaving WebSocket mode enabled', flush=True)
        break
    time.sleep(5)
else:
    print('No confirmation within five minutes; restoring normal Desktop', flush=True)
    current = desktop_pid()
    if current is not None:
        stop(current)
    launch('')
    print('Normal Desktop restored', flush=True)
