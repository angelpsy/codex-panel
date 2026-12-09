#!/usr/bin/env python3
"""User-run cancellation probe; restricted to the dedicated chat. Never resumes."""
import sys
from pathlib import Path
import re
import subprocess
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
sys.path.insert(0, str(ROOT / 'scripts'))
from panel.adapters.outbound.desktop import DesktopClient
from panel.adapters.outbound import desktop_queue as batch
from test_chat import test_chat_id
from panel.adapters.outbound.request_state import write
from panel.adapters.outbound.recovery_files import available
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.settings import Settings

cycle = None
CLI='/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
LOG=ROOT/'.local/cancel-test.json'
state={}

def checkpoint(phase,**values):
    state.update(values,phase=phase);write(LOG,state);print(phase,flush=True)

def wait(check,timeout=15):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        result=check()
        if result:return result
        time.sleep(.25)
    raise TimeoutError('Confirmation timed out: '+state['phase'])

def queue_ids():
    return {r[0] for r in cycle.query('queue_1.sqlite','select id from queued_items where thread_id=?',(cycle.thread_id,))}

def turn_status(turn):
    rows=cycle.query('thread_history_1.sqlite','select status from thread_turns where thread_id=? and turn_id=?',(cycle.thread_id,turn))
    return rows[0][0] if rows else None

def send(marker,seconds):
    prompt=(marker+'\nЭто технический тест отмены. Не читай файлы и не выполняй ревью. '
        +'Один раз вызови clock.sleep на '+str(seconds*1000)+' мс (или sleep '+str(seconds)+'). '
        +'Затем ответь одной строкой: тест завершён.')
    after=cycle.query('thread_history_1.sqlite','select coalesce(max(rollout_ordinal),-1) from thread_items where thread_id=?',(cycle.thread_id,))[0][0]
    # Save before dispatch: failures never cause an automatic resend.
    checkpoint('sending',sendingMarker=marker)
    result=subprocess.run([CLI,'queue','--thread',cycle.thread_id,'--message',prompt],capture_output=True,text=True,timeout=20)
    match=re.search(r'Queued message ([0-9a-f-]+) for thread',result.stdout)
    if result.returncode or not match:raise RuntimeError('Delivery uncertain; inspect Desktop before retrying')
    item=dict(marker=marker,prompt=prompt,afterOrdinal=after,queueId=match.group(1))
    state.setdefault('items',[]).append(item);checkpoint('queued')
    return item

def press(action,marker):
    return cycle.preset(action,dict(threadId=cycle.thread_id,marker=marker,expiresAt=time.time()+15))

def require_empty_composer():
    result=cycle.preset('test_stop_turn',dict(threadId=cycle.thread_id,
        marker='PANEL_CANCEL_TEST_PREFLIGHT',inspectOnly=True,expiresAt=time.time()+18))
    write(ROOT/'.local/cancel-ui-preflight.json',result)
    windows=[w for w in result.get('observation',{}).get('windows',[]) if w.get('focused')]
    if len(windows)!=1 or windows[0].get('composerContentLengths',windows[0].get('composerTextLengths'))!=[0]:
        raise RuntimeError('Test chat composer is nonempty or could not be verified. '
            'Save its draft elsewhere, clear text/attachments, then retry. No messages sent; '
            'inspect .local/cancel-ui-preflight.json')


def require_running_ui(marker,turn):
    observations=[]
    for attempt in range(3):
        before=turn_status(turn)
        result=cycle.preset('test_stop_turn',dict(threadId=cycle.thread_id,marker=marker,
            inspectOnly=True,expiresAt=time.time()+18))
        after=turn_status(turn)
        observations.append(dict(before=before,after=after,ack=result,time=time.time()))
        write(ROOT/'.local/cancel-ui-active.json',dict(threadId=cycle.thread_id,
            turnId=turn,observations=observations))
        if before!='inProgress' or after!='inProgress':
            raise RuntimeError('Test turn ended during UI inspection; no additional messages sent')
        windows=result.get('observation',{}).get('windows',[])
        if any(w.get('focused') and w.get('markerFound') and w.get('stopButtons')==1 for w in windows):
            checkpoint('running_ui_confirmed')
            return
        if attempt<2:time.sleep(1)
    raise RuntimeError('History says inProgress but Desktop has no matching running UI (Queue may replace Stop when a draft or attachment is present); '
        'no additional messages sent. Inspect .local/cancel-ui-active.json')


def main():
    global cycle
    cycle = DesktopClient(test_chat_id(ROOT), root=ROOT)
    state.update(threadId=cycle.thread_id, startedAt=time.time(), phase='preflight')
    database = SQLiteStore(Settings.local().require_database())
    runtime = database.path.parent / (database.path.name + '.runtime')
    if not runtime.is_dir():
        raise RuntimeError('Start the SQLite panel first')
    with available(runtime / f'thread-{cycle.thread_id}.lock') as free:
        if not free:
            raise RuntimeError('The panel is already working in the test chat')
        with batch.navigation(ROOT):
            run_probe(database)
    confirm_pause()


def run_probe(database):
    with database.snapshot() as tx:
        if tx.pending(cycle.thread_id) or tx.active_session(cycle.thread_id):
            raise RuntimeError('Resolve pending panel requests in the test chat first')
        if tx.chat(cycle.thread_id, 'paused') is not None:
            raise RuntimeError('A deliberate pause exists in SQLite; inspect the panel')
    cycle.require_idle()
    cycle.configure_execution({'model':'gpt-6-luna','effort':'low','ui':{'model':'GPT-6 Luna','effort':'Light','level':1}})
    cycle.open_chat()
    require_empty_composer()
    cycle.apply_review();cycle.wait_settings(cycle.target)
    checkpoint('luna_selected')
    prefix='PANEL_CANCEL_TEST_'+str(uuid.uuid4())
    active=send(prefix+'_RUN',30)
    turn=wait(lambda:cycle.find_turn(active['prompt'],active['afterOrdinal']))
    wait(lambda:turn_status(turn)=='inProgress')
    checkpoint('running',turnId=turn)
    require_running_ui(active['marker'],turn)
    remove=send(prefix+'_DELETE',10)
    keep=send(prefix+'_KEEP',10)
    if not {remove['queueId'],keep['queueId']}<=queue_ids():raise RuntimeError('Queue advanced before deletion; no UI click')
    press('test_delete_queue',remove['marker'])
    wait(lambda:remove['queueId'] not in queue_ids())
    if cycle.find_turn(remove['prompt'],remove['afterOrdinal']):raise RuntimeError('Deletion lost race: request already started')
    checkpoint('deletion_confirmed')
    if turn_status(turn)!='inProgress' or keep['queueId'] not in queue_ids():raise RuntimeError('Running turn changed; no Stop click')
    with database.transaction() as tx:
        tx.save_chat(cycle.thread_id, 'paused', {
            'threadId': cycle.thread_id, 'turnId': turn, 'time': time.time(),
            'reason': 'Cancellation test: user stop; do not auto Resume',
        })
    checkpoint('stop_requested')
    press('test_stop_turn',active['marker'])
    wait(lambda:turn_status(turn)=='interrupted')
    checkpoint('interruption_confirmed')


def confirm_pause():
    remove, keep = state['items'][-2:]
    # Release navigation locks so the observation does not itself block Resume.
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        if cycle.find_turn(remove['prompt'],remove['afterOrdinal']):
            raise RuntimeError('Deleted request appeared in history')
        if keep['queueId'] not in queue_ids() or cycle.find_turn(keep['prompt'],keep['afterOrdinal']):
            raise RuntimeError('Remaining request resumed unexpectedly')
        time.sleep(.5)
    checkpoint('passed',observationSeconds=15)
    print('Deleted one queued message; stopped the running turn; remaining request stayed queued for 15 seconds.')
    print('Luna and the paused request are intentionally retained. No Resume or model restoration was sent.')

if __name__=='__main__':
    try:main()
    except Exception as error:
        if state:
            checkpoint('needs_attention',error=str(error))
        raise SystemExit('Stopped: '+str(error)+'\nInspect '+str(LOG)+'. No automatic resend or Resume.')
