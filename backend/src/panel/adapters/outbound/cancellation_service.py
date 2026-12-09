"""Desktop cancellation adapter assembled with explicit storage/UI dependencies."""
import logging
from panel.modules.execution.application.execution_ports import DesktopObservation
from panel.modules.execution.domain.state import ACTIVE_CANCEL as ACTIVE, WAITING
from dataclasses import replace
from panel.modules.execution.domain.cancellation import (CancellationAvailability, CancellationBarrier, CancellationBlock, CancellationTarget, target)
from panel.modules.shared.interrupts import RuntimeStopping
from panel.modules.execution.application.execution import CancelConflict, advance_cancellation, guard_cancellation as guard, submit_cancellation as submit


class CancellationService:
    def __init__(self, *, records, query, observation: DesktopObservation, dispatch, effects, navigation, clock, new_id, check_barrier):
        self.records, self.query, self.dispatch = records, query, dispatch
        self.observation = observation
        self.effects, self.navigation, self.clock = effects, navigation, clock
        self.new_id, self.check_barrier = new_id, check_barrier

    def locate(self, rid, *, records=None):
        records = self.records if records is None else records
        state = records.request(rid)
        journal = records.journal(rid)
        if journal is None:
            return CancellationTarget('unsent' if state['status'] == WAITING else 'unknown')
        tid = state['threadId']
        if journal.get('threadId') != tid or not journal.get('prompt') or 'afterOrdinal' not in journal:
            return CancellationTarget('unknown')
        match = self.observation.match_history(tid, journal['prompt'], journal['afterOrdinal'])
        queued = bool(journal.get('queueId') and self.observation.queued(tid, journal['queueId']))
        outcome = active = None
        turn = match.unique_turn_id
        if turn is not None and not queued:
            outcome = self.observation.observe_status(tid, turn).status
            latest = self.observation.active(tid)
            active = latest[0] if len(latest) == 1 else None
        return target(match.turn_ids, queued, journal.get('queueId'), outcome, active)

    def view(self, rid, *, records=None):
        records = self.records if records is None else records
        result = {'cancelOperation': records.operation(rid)}
        operation = result['cancelOperation']
        if operation and operation['status'] in ACTIVE+('deleted','stopped'):
            return result
        available = self.availability(rid, records=records)
        if available.kind is not None:
            result['cancelKind'] = available.kind
        if available.reason is not None:
            result['cancelUnavailable'] = available.reason
        if available.block is not None:
            result['cancelBlock'] = available.block
        return result

    def availability(self, rid, *, records=None):
        records = self.records if records is None else records
        live = self.locate(rid, records=records)
        if live.kind == 'running':
            return CancellationAvailability(kind='stop')
        if live.kind == 'queued':
            journal = records.journal(rid)
            marker = journal.get('cancelMarker', '[Codex Panel request: '+rid+']')
            if marker not in ' '.join(journal['prompt'].split())[:77]:
                return CancellationAvailability(
                    reason='Старый запрос: маркер скрыт в превью. Удалите его в Desktop.',
                    block=CancellationBlock.MARKER_NOT_VISIBLE,
                )
            return CancellationAvailability(kind='delete')
        return CancellationAvailability()

    def start(self, rid):
        if not self.dispatch(rid, self.run):
            raise CancelConflict('Отмена уже выполняется')

    def schedule_due(self):
        for request_id in self.records.due_confirmations(self.clock.time()):
            try:
                self.dispatch(request_id, self.run)
            except RuntimeStopping:
                return

    def submit(self, rid, tid, kind):
        return submit(rid, tid, kind, self.records, self.availability, self.locate, self.start,
                      self.clock.time, self.new_id,
                      lambda key: logging.exception('Cancellation failed for request %s', key))

    def has_unique_title(self, tid, title):
        matches = self.query('state_5.sqlite',
            "select id from threads where coalesce(nullif(trim(name),''),'Без названия')=?", (title,))
        return matches == [(tid,)]

    def guard(self, rid, operation_id, identity="marker"):
        op = self.records.load_operation(rid)
        if op is None:
            raise ValueError('Команда отмены устарела')
        if self.check_barrier and self.records.barrier(op.thread) != CancellationBarrier(rid, operation_id):
            raise ValueError('Команда отмены устарела')
        if self.check_barrier and self.records.confirmation(op.thread, operation_id) is not None:
            raise ValueError('Команда отмены устарела')
        return guard(rid, operation_id, identity, op, self.locate,
                     self.has_unique_title, self.clock.time)

    def run(self, rid):
        if self.navigation is None:
            raise RuntimeError('Cancellation requires the SQLite panel runtime')
        op = self.records.load_operation(rid)
        if op is None:
            return
        with self.records.lease(op.thread, blocking=True):
            op = self.records.load_operation(rid)
            if op is None or op.status not in ACTIVE:
                return
            try:
                if op.status == 'working':
                    # A restarted confirmation needs observation only.
                    effects = self.effects(rid, self.locate, observe_only=True)
                else:
                    effects = self.effects(rid, self.locate)
                advance_cancellation(op, effects, self.records, self.clock, lambda: self.navigation(op))
            except RuntimeStopping:
                return  # Durable intent remains available for recovery.
            except Exception as error:
                logging.exception('Cancellation failed for request %s', rid)
                self.records.finish(replace(op, status='failed', error=str(error), finished_at=self.clock.time()))
