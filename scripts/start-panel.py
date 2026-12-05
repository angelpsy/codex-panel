#!/usr/bin/env python3
"""User-run startup: open dependencies once, then serve while Codex warms up."""
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from panel_tls import prepare

def main():
    env=dict(os.environ)
    env.setdefault('PANEL_HOST','0.0.0.0')
    prepare(ROOT,env)
    if sys.platform=='darwin' and os.environ.get('PANEL_OPEN_APPS','1')!='0':
        for bundle,label in [('com.openai.codex','Codex Desktop'),('org.hammerspoon.Hammerspoon','Hammerspoon')]:
            try:
                result=subprocess.run(['/usr/bin/open','-g','-b',bundle],capture_output=True,text=True,timeout=10)
                if result.returncode:print(label+': запустите вручную — '+result.stderr.strip(),flush=True)
            except (OSError,subprocess.TimeoutExpired) as error:
                print(label+': не удалось запустить — '+str(error),flush=True)
    os.execve(sys.executable,[sys.executable,'-B',str(ROOT/'src/server.py')],env)

if __name__=='__main__':
    try:main()
    except (OSError,RuntimeError,subprocess.SubprocessError) as error:
        print('HTTPS не запущен: '+str(error),file=sys.stderr)
        sys.exit(1)
