#!/usr/bin/env python3
"""Restore normal Desktop after the failed tools-preservation experiment."""
import os
import signal
import subprocess
import time

helper = 17125
try:
    command = subprocess.check_output(['ps','-p',str(helper),'-o','command='],text=True)
    if 'experiment-desktop-websocket.py' in command:
        os.kill(helper, signal.SIGTERM)
except subprocess.CalledProcessError:
    pass
app='/Applications/ChatGPT.app/Contents/MacOS/ChatGPT'
rows=subprocess.check_output(['ps','-axo','pid=,comm='],text=True)
pids=[int(line.strip().split(None,1)[0]) for line in rows.splitlines() if line.strip().split(None,1)[-1]==app]
for pid in pids:
    os.kill(pid,signal.SIGTERM)
for _ in range(60):
    running=subprocess.check_output(['ps','-axo','comm='],text=True).splitlines()
    if app not in [x.strip() for x in running]: break
    time.sleep(.5)
else:
    raise SystemExit('Desktop did not exit')
cli='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
subprocess.run([cli,'app-server','daemon','stop'],check=True)
subprocess.run(['/usr/bin/open','-a','/Applications/ChatGPT.app','--env','CODEX_APP_SERVER_WS_URL=','--env','CODEX_APP_SERVER_USE_LOCAL_DAEMON=0'],check=True)
print('Normal Desktop launched; shared daemon stopped',flush=True)
