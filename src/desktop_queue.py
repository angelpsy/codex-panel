"""Submit contiguous groups to Desktop; hold navigation only for UI operations."""
import fcntl
import json
import re
import subprocess
import time
from contextlib import contextmanager

from codex_data import TURN_FINISHED, active_turn, queued_items, turn_status_rows
from desktop import BASELINE, BASELINE_UI, DEFAULT_EXECUTION
from request_state import ATTENTION, TERMINAL, WAITING, delivery_path, read, save_delivery, terminal_status, write


def requests(data, thread=None):
    records = []
    for path in data.glob('*/request.json'):
        try:
            state = read(path)
            if thread is not None and state['threadId'] != thread:
                continue
            journal = delivery_path(path)
            state['status'] = terminal_status(state, read(journal) if journal.exists() else None)
            if state['status'] not in TERMINAL:
                created = state.get('createdAt', path.stat().st_ctime)
                records.append((created, path, state))
        except (OSError, ValueError, KeyError):
            if thread is not None:
                raise  # A delivery with unreadable evidence must not be bypassed.
            continue  # Recovery can still inspect the other records.
    return [(path, state) for _, path, state in sorted(records, key=lambda item: item[:2])]


@contextmanager
def navigation(root):
    with (root/'.local/ui-cycle.lock').open('a') as cycle_lock, (root/'.local/ui-navigation.lock').open('a') as nav_lock:
        fcntl.flock(cycle_lock, fcntl.LOCK_EX)
        fcntl.flock(nav_lock, fcntl.LOCK_EX)
        yield


def run(root, data, thread, cycle, cli):
    members = []
    completed = []
    pause_path = data / ('thread-' + thread + '-paused.json')
    cancel_path = data / ('thread-' + thread + '-cancel.json')
    manual_path = data / ('thread-' + thread + '-manual-mode.json')
    initial_manual = read(manual_path) if manual_path.exists() else None

    def manual_mode():
        return read(manual_path) if manual_path.exists() else None

    def effective_config(config):
        manual = manual_mode()
        # A choice made during this worker takes priority over remaining groups.
        if manual and manual != initial_manual:
            return manual
        return config

    def verify_settings(config):
        expected = effective_config(config)
        if cycle.settings() != (expected['model'], expected['effort']):
            raise RuntimeError('Chat model changed outside the panel during Desktop queue execution')
        return expected


    def require_unpaused():
        if pause_path.exists():
            raise RuntimeError('Queue deliberately paused; automatic Resume is disabled')


    def await_cancellation():
        deadline=time.monotonic()+90
        while cancel_path.exists():
            require_unpaused()
            if time.monotonic()>deadline:
                raise TimeoutError('Cancellation needs attention; automatic queue processing stopped')
            time.sleep(.25)

    def save(member, phase, **values):
        path, state, journal = member
        journal.update(values, phase=phase)
        save_delivery(path, state, journal)

    def active():
        return bool(active_turn(cycle.query, thread))

    def queued():
        return {row[0] for row in queued_items(cycle.query, thread)}


    def append_pending(config):
        known = {str(member[0]) for member in members}
        for path, state in requests(data, thread):
            if str(path) in known:
                continue
            await_cancellation()
            require_unpaused()
            if state['status'] != WAITING or state.get('action', {}).get('execution') != config:
                break
            if (path.parent/'ui-cycle.json').exists():
                raise RuntimeError('Existing delivery journal requires inspection before sending')
            after = cycle.query('thread_history_1.sqlite',
                'select coalesce(max(rollout_ordinal),-1) from thread_items where thread_id=?', (thread,))[0][0]
            marker = '[CP:' + state['requestId'] + ']'
            prompt = marker + '\n' + state['prompt'] + '\n\n[Codex Panel request: ' + state['requestId'] + ']'
            journal = dict(threadId=thread, requestId=state['requestId'], prompt=prompt,
                           afterOrdinal=after, target=list(cycle.target), targetUI=cycle.target_ui,
                           cancelMarker=marker, batchMode=True, restoreTarget=list(BASELINE))
            member = (path, state, journal)
            members.append(member)
            save(member, 'enqueueing')
            result = subprocess.run([cli, 'queue', '--thread', thread, '--message', prompt],
                                    text=True, capture_output=True, timeout=20)
            match = re.search(r'Queued message ([0-9a-f-]+) for thread', result.stdout)
            if result.returncode or not match:
                raise RuntimeError('Queue delivery uncertain: ' + result.stderr.strip())
            save(member, 'desktop_queued', queueId=match.group(1))

    try:
        while True:
            require_unpaused()
            await_cancellation()
            pending = requests(data, thread)
            if not pending:
                return
            if pending[0][1]['status'] != WAITING:
                return  # An unresolved older delivery must be inspected, never resent.
            config = pending[0][1].get('action', {}).get('execution')
            if config is None:
                config = DEFAULT_EXECUTION
                pending[0][1].setdefault('action', {})['execution'] = config
                write(pending[0][0], pending[0][1])
            with navigation(root):
                cycle.configure_execution(effective_config(config))
                cycle.open_chat()
                if cancel_path.exists(): raise RuntimeError('Cancellation requested during navigation')
                cycle.apply_review()
                cycle.wait_settings(cycle.target)
            members = []
            deadline = time.monotonic() + 3600
            resumed = set()
            missing_since = {}
            while True:
                # Read the confirmed preference only after any UI switch completes.
                with navigation(root):
                    effective = verify_settings(config)
                    cycle.configure_execution(effective)
                require_unpaused()
                await_cancellation()
                append_pending(config)
                queue_ids = queued()
                running = active()
                finished = True
                for member in members:
                    journal = member[2]
                    if journal['phase']=='cancelled':
                        continue
                    turn = cycle.find_turn(journal['prompt'], journal['afterOrdinal'])
                    outcome = None
                    if turn:
                        rows = turn_status_rows(cycle.query, thread, turn)
                        outcome = rows[0][0] if rows else None
                    if outcome == 'interrupted':
                        write(pause_path, dict(threadId=thread, turnId=turn,
                            reason='Turn interrupted; explicit continuation required', time=time.time()))
                        save(member, 'group_finishing', turnId=turn, turnStatus=outcome)
                        require_unpaused()
                    if outcome in TURN_FINISHED:
                        if journal.get('turnStatus') != outcome:
                            save(member, 'group_finishing', turnId=turn, turnStatus=outcome)
                    else:
                        finished = False
                        if turn and journal['phase'] != 'running':
                            save(member, 'running', turnId=turn)
                        if not turn and journal['queueId'] not in queue_ids:
                            since = missing_since.setdefault(journal['queueId'], time.monotonic())
                            if time.monotonic() - since > 10:
                                save(member, 'cancelled', cancelReason='Removed from Desktop queue before execution')
                        else:
                            missing_since.pop(journal['queueId'], None)
                if finished and not queue_ids and not running:
                    break
                own_ids = {member[2]['queueId'] for member in members}
                signature = frozenset(queue_ids)
                if queue_ids and queue_ids <= own_ids and not running and signature not in resumed:
                    with navigation(root):
                        cycle.open_chat()
                        if not cancel_path.exists() and not active() and queued() == queue_ids:
                            require_unpaused()
                            cycle.preset('resume_queue')
                    resumed.add(signature)
                if time.monotonic() > deadline:
                    raise TimeoutError('Desktop queue completion remains unknown after one hour')
                time.sleep(2)
            for member in members:
                if member[2]['phase']!='cancelled':
                    save(member, 'completed_group' if member[2]['turnStatus'] == 'completed' else 'failed_group')
            completed.extend(members)
            members = []
            pending = requests(data, thread)
            if pending and pending[0][1]['status'] == WAITING:
                continue  # Apply the next group's settings, without an intermediate Medium.
            with navigation(root):
                cycle.open_chat()
                # Recheck after navigation: user messages may have arrived meanwhile.
                if cancel_path.exists(): raise RuntimeError('Cancellation requested before restoration')
                if active() or queued():
                    raise RuntimeError('New Desktop activity prevents restoring Medium')
                verify_settings(config)
                manual = manual_mode()
                target = (manual['model'], manual['effort']) if manual else BASELINE
                target_ui = manual['ui'] if manual else BASELINE_UI
                if cycle.settings() != target:
                    cycle.preset('restore', target_ui)
                    cycle.wait_settings(target)
                for member in completed:
                    member[2].update(restoreTarget=list(target), manualModePreserved=bool(manual))
            for member in completed:
                if member[2]['phase']!='cancelled':
                    save(member, 'completed' if member[2]['turnStatus'] == 'completed' else 'failed_restored')
            return
    except Exception as error:
        if not members and not completed:
            pending = requests(data, thread)
            if pending and pending[0][1]['status'] == WAITING:
                path, state = pending[0]
                state.update(status=ATTENTION, error=str(error))
                write(path, state)
        for member in members + completed:
            if member[2]['phase']=='cancelled':
                continue
            if member[2].get('turnStatus') in ('completed','failed','interrupted'):
                save(member, 'completed_group' if member[2]['turnStatus']=='completed' else 'failed_group', restorationError=str(error))
            else:
                save(member, ATTENTION, error=str(error), stoppedAtPhase=member[2]['phase'])
        raise
