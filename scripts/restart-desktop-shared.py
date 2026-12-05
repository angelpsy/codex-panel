#!/usr/bin/env python3
"""One-off authorized restart; refuses to kill an unexpected process."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

pid = int(sys.argv[1])
expected = '/Applications/ChatGPT.app/Contents/MacOS/ChatGPT'
actual = subprocess.check_output(['ps', '-p', str(pid), '-o', 'comm='], text=True).strip()
if actual != expected:
    raise SystemExit('Unexpected Desktop process: refusing restart')
print('Stopping Desktop PID', pid, flush=True)
os.kill(pid, signal.SIGTERM)
for _ in range(60):
    result = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='], capture_output=True, text=True)
    if result.returncode != 0 or result.stdout.strip().startswith('Z'):
        break
    time.sleep(0.5)
else:
    raise SystemExit('Desktop did not exit; no force kill performed')
subprocess.run(['/usr/bin/open', '-a', '/Applications/ChatGPT.app', '--env', 'CODEX_APP_SERVER_USE_LOCAL_DAEMON=1'], check=True)
print('Desktop launched with shared daemon enabled', flush=True)
time.sleep(15)
probe = Path(__file__).with_name('probe-app-server.py')
subprocess.run(['/tmp/codex-panel-probe-venv/bin/python', str(probe)], check=True)
