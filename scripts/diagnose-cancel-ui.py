#!/usr/bin/env python3
"""User-run read-only AX inspection; never queues messages or presses buttons."""
import sys
import json
from pathlib import Path
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
sys.path.insert(0, str(ROOT / 'scripts'))
from panel.adapters.outbound.desktop import DesktopClient
from panel.adapters.outbound import desktop_queue as batch
from test_chat import test_chat_id

def main():
    cycle = DesktopClient(test_chat_id(ROOT), root=ROOT)
    (ROOT/'.local').mkdir(parents=True,exist_ok=True)
    with batch.navigation(ROOT):
        cycle.open_chat()
        result=cycle.preset('test_delete_queue',dict(threadId=cycle.thread_id,
            marker='PANEL_CANCEL_TEST_INSPECT_ONLY',inspectOnly=True,expiresAt=time.time()+18))
    output=ROOT/'.local/cancel-ui-diagnostic.json'
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    for window in result.get('observation',{}).get('windows',[]):
        print(json.dumps({key:window.get(key) for key in ('title','focused','main','visited','roles','controls')},ensure_ascii=False))
    print('No messages sent or buttons pressed. Diagnostic:',output)


if __name__=='__main__':
    main()
