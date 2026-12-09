"""Reconcile a delivery using Desktop evidence without issuing Desktop commands."""
from dataclasses import replace

from panel.modules.execution.application.execution_ports import DesktopObservation, HistoryMatch, RecoveryRepository
from panel.modules.execution.application.storage import RemovalCandidate
from panel.modules.execution.domain.state import ATTENTION, OUTCOME_UNKNOWN, TERMINAL
from panel.modules.execution.domain.execution import TURN_FINISHED
from panel.modules.shared.errors import RequestConflict, RequestNotFound


MIN_STABLE_ABSENCE = 3
DESKTOP_REMOVAL = 'Removed from Desktop after stable reconciliation'


def reconcile(key, store: RecoveryRepository, observation: DesktopObservation, clock, *, thread=None):
    tid = store.recovery_state(key).thread
    if thread is not None and thread != tid:
        raise RequestNotFound(key)
    with store.thread_available(tid) as free:
        if not free:
            if thread is not None:
                raise BlockingIOError('Desktop занят сверкой этого чата. Повторите проверку.')
            return 'unknown'
        state, journal = store.recovery_state(key), store.evidence(key)
        cancellation = store.cancel_operation(key)
        if cancellation is not None and cancellation.status == 'deleted':
            return 'deleted'
        if cancellation is not None and cancellation.status == 'stopped':
            return 'interrupted'
        if journal is not None and journal.turn_status in TURN_FINISHED:
            return journal.turn_status
        if journal and journal.phase == 'cancelled' and journal.cancel_reason == DESKTOP_REMOVAL:
            return 'deleted'
        if journal is None or state.status not in {ATTENTION, OUTCOME_UNKNOWN} or journal.phase in TERMINAL:
            if thread is not None:
                raise RequestConflict('Исход этого запроса сейчас не требует сверки')
            return 'unknown'

        queue_id = journal.queue_id
        if queue_id and observation.queued(tid, queue_id):
            remember_presence(store, state, 'queued')
            return 'queued'
        prompt, after = journal.prompt, journal.checkpoint
        match = observation.match_history(tid, prompt, after) if prompt and after is not None else HistoryMatch(frozenset())
        turn = match.unique_turn_id
        if turn is not None:
            outcome = observation.observe_status(tid, turn).status
            if outcome == 'inProgress':
                remember_presence(store, state, 'running', turn=turn)
                return 'running'
            if outcome in TURN_FINISHED:
                phase = 'completed_group' if outcome == 'completed' else 'failed_group'
                store.backup(key)
                finished = replace(journal, phase=phase, error=None, turn_id=turn,
                                   turn_status=outcome, reconciled_at=clock.time())
                summary = replace(state, status=phase, error=None, desktop_status=phase,
                                  absent_since=None, removal_candidate=None)
                store.save_evidence(summary, finished)
                return outcome

        checkpoint = None
        if (queue_id and prompt and after is not None and not match.turn_ids
                and not journal.turn_id and not state.observed_turn_id):
            checkpoint = observation.removal_checkpoint(tid, queue_id, after)
        if queue_id or journal.phase == OUTCOME_UNKNOWN:
            return reconcile_absence(store, state, journal, checkpoint, clock.time())
        return 'unknown'


def remember_presence(store, state, status, *, turn=None):
    observed = replace(state, desktop_status=status, observed_turn_id=turn if turn is not None else state.observed_turn_id,
                       absent_since=None, removal_candidate=None)
    if observed != state:
        store.write_recovery(observed)


def reconcile_absence(store, state, journal, checkpoint, now):
    current = replace(state, desktop_status=None)
    previous = state.removal_candidate
    if checkpoint is None:
        current = replace(current, removal_candidate=None)
    elif previous is None or previous.checkpoint != checkpoint:
        current = replace(current, removal_candidate=RemovalCandidate(checkpoint, now))
    elif now - previous.since >= MIN_STABLE_ABSENCE:
        store.backup(state.request_id)
        cancelled = replace(journal, phase='cancelled', error=None, reconciled_at=now, cancel_reason=DESKTOP_REMOVAL)
        store.save_evidence(replace(current, absent_since=None, removal_candidate=None), cancelled)
        return 'deleted'

    if journal.phase != OUTCOME_UNKNOWN:
        if current.absent_since is None:
            current = replace(current, absent_since=now)
        elif now - current.absent_since >= 10:
            store.backup(state.request_id)
            unknown = replace(journal, phase=OUTCOME_UNKNOWN, error=None, reconciled_at=now)
            store.save_evidence(replace(current, absent_since=None), unknown)
            return 'unknown'
    if current != state:
        store.write_recovery(current)
    return 'unknown'
