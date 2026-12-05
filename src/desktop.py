#!/usr/bin/env python3
"""Desktop UI adapter and read-only Codex history access."""
import json
import os
from pathlib import Path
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
    print('Opening the selected chat in Desktop', flush=True)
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
