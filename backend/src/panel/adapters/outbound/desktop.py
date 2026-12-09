#!/usr/bin/env python3
"""Desktop UI adapter and read-only Codex history access."""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from panel.adapters.outbound import codex_data
from panel.project_paths import project_root
from panel.modules.execution.domain.execution import BASELINE
BASELINE_UI = {'model': 'GPT-6 Astra', 'effort': 'Medium', 'level': 2}
DEFAULT_EXECUTION = {
    'model': 'gpt-6-astra', 'effort': 'xhigh',
    'ui': {'model': 'GPT-6 Astra', 'effort': 'Extra High', 'level': 4},
}


def codex_home():
    return Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')).expanduser().resolve()


class DesktopError(RuntimeError):
    """Desktop did not acknowledge or verify the requested operation."""


def profile_settings(query, thread):
    rows = query('state_5.sqlite', 'select model,reasoning_effort from threads where id=?', (thread,))
    if len(rows) != 1:
        raise DesktopError('Selected chat not found')
    row = rows[0]
    return (row['model'], row['reasoning_effort']) if isinstance(row, dict) else tuple(row)


class DesktopClient:
    def __init__(self, thread_id, *, root=None, home=None):
        self.thread_id = thread_id
        self.root = project_root() if root is None else root
        self.home = home if home is not None else codex_home()

    def configure_execution(self, config):
        ui = config['ui']
        if not all(isinstance(value, str) and value.strip() for value in
                   (config['model'], config['effort'], ui['model'], ui['effort'])):
            raise ValueError('Model and effort must be nonempty strings')
        if type(ui['level']) is not int or not 1 <= ui['level'] <= 10:
            raise ValueError('UI reasoning level must be between 1 and 10')
        self.target = (config['model'], config['effort'])
        self.target_ui = dict(ui)


    def apply_review(self):
        if self.target == (DEFAULT_EXECUTION['model'], DEFAULT_EXECUTION['effort']) and self.target_ui == DEFAULT_EXECUTION['ui']:
            return self.preset('review')
        return self.preset('restore', self.target_ui)


    def query(self, database, sql, args=()):
        return codex_data.query(self.home, database, sql, args)


    def settings(self):
        return profile_settings(self.query, self.thread_id)


    def require_idle(self):
        # Match the panel: only the latest turn determines current activity.
        if codex_data.active_turn(self.query, self.thread_id):
            raise DesktopError('Selected chat has a running turn')
        if codex_data.queued_items(self.query, self.thread_id):
            raise DesktopError('Selected chat has queued messages')


    def open_chat(self):
        # The preset operates on the foreground composer, whereas queue uses self.thread_id.
        # Route Desktop to the same chat before every UI operation. The deep link is
        # asynchronous; this prototype gives navigation time to settle. It does not
        # yet provide a verified active-thread identity or protection from user input.
        subprocess.run(['/usr/bin/open', 'codex://threads/' + self.thread_id], check=True, timeout=10)
        print('Opening the selected chat in Desktop', flush=True)
        time.sleep(2)


    def preset(self, name, values=None):
        request_id = str(uuid.uuid4())
        if values is not None:
            target = Path.home() / '.hammerspoon/codex-panel-target.json'
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps({'requestId': request_id, 'values': values}))
            temp.replace(target)
        subprocess.run(['sh', str(self.root / 'scripts/codex-preset.sh'), name, request_id], check=True, timeout=10)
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
                    raise DesktopError('Hammerspoon: ' + status.get('detail', 'unknown failure') + '; observation=' + json.dumps(status.get('observation'), ensure_ascii=False))
                expected_phase = 'dispatched' if name == 'ping' else 'verified_ui'
                if status.get('phase') == expected_phase:
                    if status.get('version') != 7:
                        raise DesktopError('Old Hammerspoon adapter loaded; use Reload Config')
                    print('Hammerspoon ' + expected_phase + ': ' + name, flush=True)
                    return status
            time.sleep(.2)
        if last_status:
            raise TimeoutError('Hammerspoon did not verify the UI preset; last phase: ' +
                               str(last_status.get('phase')) + '; ' + str(last_status.get('detail')))
        raise TimeoutError('No matching Hammerspoon acknowledgement; ensure Hammerspoon is running and use Reload Config')


    def wait_settings(self, expected, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.settings() == expected:
                return
            time.sleep(.5)
        raise TimeoutError('Preset mismatch: expected ' + repr(expected) + '; observed ' + repr(self.settings()))


    def find_turn(self, prompt, after):
        ids = codex_data.matching_turns(self.query, self.thread_id, prompt, after)
        if len(ids) > 1:
            raise DesktopError('Duplicate matching turns; manual reconciliation required')
        return next(iter(ids), None)
