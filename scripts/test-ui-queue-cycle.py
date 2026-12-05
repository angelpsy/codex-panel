#!/usr/bin/env python3
"""User-run smoke test on the dedicated chat. Never writes Codex databases."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
THREAD = 'e3e18448-3cb9-524b-a4d9-76ee58835acd'
# These IDs match the user's existing codex-presets.lua (GPT-6 Astra).
BASELINE = ('gpt-6-astra', 'medium')
REVIEW = ('gpt-6-astra', 'xhigh')
REVIEW_UI = {'model': 'GPT-6 Astra', 'effort': 'Extra High', 'level': 4}
CODEX_HOME = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
RUNTIME = ROOT / '.local'


def configure_execution(config):
    global REVIEW, REVIEW_UI
    ui = config['ui']
    if not all(isinstance(value, str) and value.strip() for value in
               (config['model'], config['effort'], ui['model'], ui['effort'])):
        raise ValueError('Model and effort must be nonempty strings')
    if type(ui['level']) is not int or not 1 <= ui['level'] <= 10:
        raise ValueError('UI reasoning level must be between 1 and 10')
    REVIEW = (config['model'], config['effort'])
    REVIEW_UI = dict(ui)


def apply_review():
    if REVIEW == ('gpt-6-astra', 'xhigh') and REVIEW_UI == {'model': 'GPT-6 Astra', 'effort': 'Extra High', 'level': 4}:
        return preset('review')
    return preset('restore', REVIEW_UI)


def query(database, sql, args=()):
    with sqlite3.connect((CODEX_HOME / database).as_uri() + '?mode=ro', uri=True, timeout=3) as db:
        return db.execute(sql, args).fetchall()


def settings():
    rows = query('state_5.sqlite', 'select model,reasoning_effort from threads where id=?', (THREAD,))
    if len(rows) != 1:
        raise RuntimeError('Test chat not found')
    return tuple(rows[0])


def require_idle():
    # Match the panel: only the latest turn determines current activity.
    if query('thread_history_1.sqlite', "select turn_id from (select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1) where status='inProgress'", (THREAD,)):
        raise RuntimeError('Test chat has a running turn')
    if query('queue_1.sqlite', 'select id from queued_items where thread_id=?', (THREAD,)):
        raise RuntimeError('Test chat has queued messages')


def open_test_chat():
    # The preset operates on the foreground composer, whereas queue uses THREAD.
    # Route Desktop to the same chat before every UI operation. The deep link is
    # asynchronous; this prototype gives navigation time to settle. It does not
    # yet provide a verified active-thread identity or protection from user input.
    subprocess.run(['/usr/bin/open', 'codex://threads/' + THREAD], check=True, timeout=10)
    print('Opening the dedicated test chat in Desktop', flush=True)
    time.sleep(2)


def preset(name, values=None):
    request_id = str(uuid.uuid4())
    if values is not None:
        target = Path.home() / '.hammerspoon/codex-panel-target.json'
        temp = target.with_suffix('.tmp')
        temp.write_text(json.dumps({'requestId': request_id, 'values': values}))
        temp.replace(target)
    subprocess.run(['sh', str(ROOT / 'scripts/codex-preset.sh'), name, request_id], check=True, timeout=10)
    status_path = Path.home() / '.hammerspoon/codex-panel-status.json'
    # Each AX traversal crosses process boundaries. Twenty scans can take
    # considerably longer than the timer delays alone, even with no banner.
    deadline = time.monotonic() + (45 if name == 'resume_queue' else 20 if name in ('test_delete_queue', 'test_stop_turn', 'delete_queue', 'stop_turn') else 10)
    last_status = None
    while time.monotonic() < deadline:
        try:
            status = json.loads(status_path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            status = {}
        if status.get('requestId') == request_id and status.get('preset') == name:
            last_status = status
            if status.get('phase') == 'failed':
                raise RuntimeError('Hammerspoon: ' + status.get('detail', 'unknown failure') + '; observation=' + json.dumps(status.get('observation'), ensure_ascii=False))
            expected_phase = 'dispatched' if name == 'ping' else 'verified_ui'
            if status.get('phase') == expected_phase:
                if status.get('version') != 7:
                    raise RuntimeError('Old Hammerspoon adapter loaded; use Reload Config')
                print('Hammerspoon ' + expected_phase + ': ' + name, flush=True)
                return status
        time.sleep(.2)
    if last_status:
        raise TimeoutError('Hammerspoon did not verify the UI preset; last phase: ' +
                           str(last_status.get('phase')) + '; ' + str(last_status.get('detail')))
    raise TimeoutError('No matching Hammerspoon acknowledgement; ensure Hammerspoon is running and use Reload Config')


def wait_settings(expected, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if settings() == expected:
            return
        time.sleep(.5)
    raise TimeoutError('Preset mismatch: expected ' + repr(expected) + '; observed ' + repr(settings()))


def find_turn(prompt, after):
    rows = query('thread_history_1.sqlite',
                 'select turn_id,item_json from thread_items where thread_id=? and rollout_ordinal>?', (THREAD, after))
    ids = set()
    for turn_id, raw in rows:
        item = json.loads(raw)
        if item.get('type') == 'userMessage' and any(
            part.get('type') == 'text' and part.get('text') == prompt for part in item.get('content', [])
        ):
            ids.add(turn_id)
    if len(ids) > 1:
        raise RuntimeError('Duplicate matching turns; manual reconciliation required')
    return next(iter(ids), None)


def wait_turn(prompt, after, timeout=180, on_started=None):
    deadline = time.monotonic() + timeout
    start_deadline = time.monotonic() + 60
    started = False
    while time.monotonic() < deadline:
        if settings() != REVIEW:
            raise RuntimeError('Settings changed during action: expected ' + repr(REVIEW) + '; observed ' + repr(settings()) + '. No resend or automatic restoration.')
        turn_id = find_turn(prompt, after)
        if not turn_id and time.monotonic() > start_deadline:
            raise TimeoutError('Desktop has not started the queued message within 60 seconds. Inspect the queue in Desktop; no resend.')
        if turn_id:
            if not started:
                started = True
                if on_started: on_started(turn_id)
            rows = query('thread_history_1.sqlite',
                         'select status from thread_turns where thread_id=? and turn_id=?', (THREAD, turn_id))
            if rows and rows[0][0] in ('completed', 'failed', 'interrupted'):
                return turn_id, rows[0][0]
        time.sleep(1)
    raise TimeoutError('Turn completion unknown; no resend or automatic model restoration')


def verify_no_other_turns(after, expected):
    ids = {r[0] for r in query('thread_history_1.sqlite',
           'select turn_id from thread_turns where thread_id=? and rollout_ordinal>?', (THREAD, after))}
    if ids != {expected}:
        raise RuntimeError('Concurrent or missing turns; automatic restoration stopped')


def resume_if_paused(state, save):
    # Only touch the queue when it contains exactly our own message.
    if find_turn(state['prompt'], state['afterOrdinal']):
        return
    rows = query('queue_1.sqlite', 'select id from queued_items where thread_id=?', (THREAD,))
    if not rows:
        return  # delivery may be transitioning to history; observer will verify
    if rows != [(state['queueId'],)]:
        raise RuntimeError('Queue contains other messages; refusing to resume them')
    if query('thread_history_1.sqlite', "select turn_id from (select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1) where status='inProgress'", (THREAD,)):
        return  # history can lag the start event; observe the exact prompt without clicking Resume
    if settings() != REVIEW:
        raise RuntimeError('Action settings changed before queue resume')
    ack = preset('resume_queue')
    save('queued', resumeAcknowledgement=ack)


def resume_existing():
    journal = RUNTIME / 'ui-cycle.json'
    with (RUNTIME / 'ui-cycle.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(journal.read_text())
        if state['threadId'] != THREAD or not state.get('queueId'):
            raise RuntimeError('No matching queued request')
        if state['phase'] != 'needs_attention' or state.get('stoppedAtPhase') != 'queued':
            raise RuntimeError('Only a stopped queue observation can be resumed')
        if state.get('targetUI'):
            configure_execution({'model': state['target'][0], 'effort': state['target'][1], 'ui': state['targetUI']})
        # Legacy requests must match the configured target before continuing.
        if tuple(state.get('target', ())) != REVIEW:
            raise RuntimeError('Saved request model is missing or unsupported; refusing to change it')
        existing_turn = find_turn(state['prompt'], state['afterOrdinal'])
        if existing_turn:
            # Delivery can succeed while the optional Resume scan times out.
            # Observe that exact turn, then use the normal guarded restoration.
            verify_no_other_turns(state['afterOrdinal'], existing_turn)
            if settings() != REVIEW:
                raise RuntimeError('Action settings changed; refusing automatic recovery')
        else:
            rows = query('queue_1.sqlite', 'select id from queued_items where thread_id=?', (THREAD,))
            if rows != [(state['queueId'],)]:
                raise RuntimeError('Expected sole queued request is missing or queue has other messages')
            if query('thread_history_1.sqlite', "select turn_id from (select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal desc limit 1) where status='inProgress'", (THREAD,)):
                raise RuntimeError('Chat is busy')
        def save(phase, **values):
            state.update(values, phase=phase)
            temp=journal.with_suffix('.tmp'); temp.write_text(json.dumps(state,ensure_ascii=False,indent=2)); temp.replace(journal)
        try:
            preset('ping')
            if not existing_turn:
                open_test_chat()
                apply_review()
                wait_settings(REVIEW)
            state['actionPrompt'] = True
            save('queued', error=None)
            finish_queued(state, save)
        except (Exception, KeyboardInterrupt) as exc:
            if state['phase'] not in ('completed','failed_restored'):
                save('needs_attention',error=str(exc),stoppedAtPhase=state['phase'])
            raise


def finish_queued(state, save):
    prompt, after = state['prompt'], state['afterOrdinal']
    resume_if_paused(state, save)
    turn_id, outcome = wait_turn(prompt, after, on_started=lambda tid: save('running', turnId=tid))
    save('turn_finished', turnId=turn_id, turnStatus=outcome)
    require_idle()
    verify_no_other_turns(after, turn_id)
    if settings() != REVIEW:
        raise RuntimeError('User settings changed; not restoring over them')
    save('opening_for_restore')
    open_test_chat()
    require_idle()
    verify_no_other_turns(after, turn_id)
    if settings() != REVIEW:
        raise RuntimeError('User settings changed while opening the chat; not restoring over them')
    save('restoring')
    ack = preset('restore', {'model': 'GPT-6 Astra', 'effort': 'Medium', 'level': 2})
    save('restoring', restoreAcknowledgement=ack)
    wait_settings(BASELINE)
    items = query('thread_history_1.sqlite',
                  'select item_json from thread_items where thread_id=? and turn_id=?', (THREAD, turn_id))
    texts = [item.get('text') for (raw,) in items
             for item in [json.loads(raw)] if item.get('type') == 'agentMessage']
    success = outcome == 'completed' and (state.get('actionPrompt', False) or ('PANEL_ONE_BUTTON_OK_' + state['requestId']) in texts)
    save('completed' if success else 'failed_restored', responseVerified=success)
    if not success:
        raise RuntimeError('Model restored, but expected response was not found')
    print('Confirmed: action finished; GPT-6 Astra / Medium restored', flush=True)


def run(prompt_text=None):
    RUNTIME.mkdir(exist_ok=True)
    with (RUNTIME / 'ui-cycle.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another UI cycle is running')
        journal = RUNTIME / 'ui-cycle.json'
        if journal.exists():
            previous = json.loads(journal.read_text())
            if previous.get('phase') not in ('completed', 'failed_restored'):
                raise RuntimeError('Previous cycle needs attention; inspect .local/ui-cycle.json before retrying')
        require_idle()
        original = settings()
        # Check the loaded URL adapter before creating a recoverable UI transaction.
        preset('ping')
        cli = shutil.which('codex') or '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'
        request_id = str(uuid.uuid4())
        marker = 'PANEL_ONE_BUTTON_OK_' + request_id
        prompt = ('Технический тест одной кнопки Codex Panel. Не вызывай инструменты, не меняй файлы. '
                  'Ответь ровно одной строкой: ' + marker)
        if prompt_text is not None:
            prompt = prompt_text + '\n\n[Codex Panel request: ' + request_id + ']'
        row = query('thread_history_1.sqlite',
                    'select coalesce(max(rollout_ordinal),-1) from thread_items where thread_id=?', (THREAD,))
        after = row[0][0]
        state = {'requestId': request_id, 'threadId': THREAD, 'original': original,
                 'actionPrompt': prompt_text is not None, 'target': REVIEW, 'targetUI': REVIEW_UI, 'restoreTarget': BASELINE, 'prompt': prompt, 'phase': 'prepared', 'afterOrdinal': after}

        def save(phase, **values):
            state.update(values, phase=phase)
            temp = journal.with_suffix('.tmp')
            with temp.open('w') as output:
                json.dump(state, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            temp.replace(journal)
            print(phase, flush=True)

        try:
            save('opening')
            open_test_chat()
            require_idle()
            save('switching')
            ack = apply_review()
            save('switching', reviewAcknowledgement=ack)
            try:
                wait_settings(REVIEW)
            except TimeoutError as exc:
                raise RuntimeError(str(exc) + '. Hammerspoon verified the active composer, but the test chat differs. '
                                   'Check that the test chat was open; nothing was queued.') from exc
            require_idle()
            save('enqueueing')
            result = subprocess.run([cli, 'queue', '--thread', THREAD, '--message', prompt],
                                    text=True, capture_output=True, timeout=20)
            if result.returncode:
                raise RuntimeError('Queue result uncertain: ' + result.stderr.strip())
            match = re.search(r'Queued message ([0-9a-f-]+) for thread', result.stdout)
            save('queued', queueId=match.group(1) if match else None)
            finish_queued(state, save)
        except (Exception, KeyboardInterrupt) as exc:
            if state['phase'] not in ('completed', 'failed_restored'):
                save('needs_attention', error=str(exc), stoppedAtPhase=state['phase'])
            raise


if __name__ == '__main__':
    try:
        configure_execution(json.loads((ROOT/'config/execution.json').read_text()))
        run()
    except (Exception, KeyboardInterrupt) as exc:
        print('Stopped:', str(exc), flush=True)
        print('Inspect .local/ui-cycle.json and the test chat. No automatic resend.', flush=True)
        raise SystemExit(1)
