"""Rules for reading request journals and projecting their status."""
import json
import uuid

TERMINAL = frozenset({'completed', 'failed_restored', 'cancelled', 'completed_group', 'failed_group'})
WAITING = 'waiting_for_chat'
ATTENTION = 'needs_attention'
ACTIVE_CANCEL = ('requested', 'working')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write(path, value):
    temporary = path.with_name(f'{path.name}.{uuid.uuid4()}.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def delivery_path(path):
    return path.with_name('ui-cycle.json')


def terminal_status(state, journal):
    phase = (journal or {}).get('phase')
    return phase if phase in TERMINAL else state['status']


def is_unsent(path, state):
    return state['status'] == WAITING and not delivery_path(path).exists()


def save_delivery(path, state, journal):
    # Persist delivery evidence before the summary. Recovery must never resend it.
    write(delivery_path(path), journal)
    state.update(status=journal['phase'], error=journal.get('error'))
    write(path, state)


def apply_delivery_view(state, journal):
    state.update(phase=journal['phase'], error=journal.get('error', state.get('error')),
                 executionTarget=journal.get('target'))
    status = terminal_status(state, journal)
    if status in TERMINAL:
        state.update(status=status, turnStatus=journal.get('turnStatus'))
    elif state.get('desktopStatus') in ('queued', 'running'):
        status = 'desktop_queued' if state['desktopStatus'] == 'queued' else 'running'
        state.update(status=status, phase=status, error=None)


def apply_cancellation_view(state):
    operation = state.get('cancelOperation') or {}
    if operation.get('status') == 'deleted':
        state.update(status='cancelled', phase='cancelled', error=None)
    elif operation.get('status') == 'stopped':
        state.update(status='failed_group', phase='failed_group', turnStatus='interrupted', error=None)
