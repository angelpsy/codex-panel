#!/usr/bin/env python3
"""User-run read-only AX inspection; never queues messages or presses buttons."""
import importlib.util
import json
from pathlib import Path
import time
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('cycle',ROOT/'scripts/test-ui-queue-cycle.py')
cycle=importlib.util.module_from_spec(spec);spec.loader.exec_module(cycle)
spec=importlib.util.spec_from_file_location('batch',ROOT/'src/desktop_queue.py')
batch=importlib.util.module_from_spec(spec);spec.loader.exec_module(batch)
def main():
    (ROOT/'.local').mkdir(parents=True,exist_ok=True)
    with batch.navigation(ROOT):
        cycle.open_test_chat()
        result=cycle.preset('test_delete_queue',dict(threadId=cycle.THREAD,
            marker='PANEL_CANCEL_TEST_INSPECT_ONLY',inspectOnly=True,expiresAt=time.time()+18))
    output=ROOT/'.local/cancel-ui-diagnostic.json'
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    for window in result.get('observation',{}).get('windows',[]):
        print(json.dumps({key:window.get(key) for key in ('title','focused','main','visited','roles','controls')},ensure_ascii=False))
    print('No messages sent or buttons pressed. Diagnostic:',output)


if __name__=='__main__':
    main()
