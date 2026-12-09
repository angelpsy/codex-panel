"""Shared cancellation and reconciliation scenarios across storage adapters."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from panel.adapters.outbound.sqlite_runtime import SQLiteCancellation, SQLiteRecords
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.modules.execution.application.cancel import advance_cancellation, submit
from panel.modules.execution.application.execution_ports import HistoryMatch, TurnObservation
from panel.modules.execution.application.reconcile import reconcile
from panel.modules.execution.application.recovery import repair
from panel.modules.execution.application.storage import RecoveryState, StopPause
from panel.modules.execution.domain.cancellation import CancellationAvailability, CancellationBarrier, CancellationTarget
from panel.modules.execution.domain.execution import DeliveryEvidence


REQUEST, THREAD, MESSAGE = 'request', 'chat', 'native'


class MemoryEvidenceStore:
    """In-memory implementation of the typed recovery and cancellation test ports."""
    def __init__(self):
        self.state = RecoveryState(REQUEST, THREAD, 'needs_attention')
        self.delivery = DeliveryEvidence('needs_attention', prompt='exact', checkpoint=0, queue_id=MESSAGE)
        self.operation = self.current_barrier = self.progress = None
        self.is_paused = False

    def requests(self): return [REQUEST]
    def recovery_state(self, key): return self.state
    def write_recovery(self, state): self.state = state
    def evidence(self, key): return self.delivery
    def cancel_operation(self, key): return self.operation
    load_operation = cancel_operation

    def backup(self, key): pass
    def thread(self, key): return THREAD
    def paused(self, thread): return self.is_paused
    def lease(self, thread): return nullcontext()
    def thread_available(self, thread): return nullcontext(True)
    def worker_available(self, key): return nullcontext(True)
    def cancellation_available(self, thread): return nullcontext(True)

    def save_evidence(self, state, journal):
        self.state = replace(state, status=journal.phase, error=journal.error)
        self.delivery = journal

    def barrier(self, thread):
        return self.current_barrier

    def begin(self, operation):
        self.operation = operation
        self.current_barrier = CancellationBarrier(operation.request_id, operation.operation_id)

    def prepare(self, operation, pause):
        self.operation = operation
        if pause is not None:
            self.is_paused = True

    def finish(self, operation):
        self.operation = operation
        self.current_barrier = self.progress = None

    def abandon_cancellation(self, operation):
        if operation.kind == 'stop':
            self.is_paused = True
        self.finish(operation)

    def confirmation(self, thread, operation):
        return self.progress if self.progress and self.progress.operation_id == operation else None

    def save_confirmation(self, thread, progress):
        self.progress = progress


class SharedExecutionRecoveryTests(unittest.TestCase):
    def stores(self, backend, root):
        if backend == 'memory':
            store = MemoryEvidenceStore()
            return store, store
        database = SQLiteStore(root / 'panel.sqlite')
        database.initialize()
        with database.transaction() as tx:
            tx.import_request(
                dict(requestId=REQUEST, threadId=THREAD, status='needs_attention', actionId='review'),
                dict(requestId=REQUEST, threadId=THREAD, phase='needs_attention', prompt='exact',
                     queueId=MESSAGE, afterOrdinal=0), None,
            )
        database = SQLiteStore(database.path)
        records = SQLiteRecords(database, root)
        return records, SQLiteCancellation(records)

    def test_shared_confirmed_delete_and_stop(self):
        for backend in ('sqlite', 'memory'):
            for kind in ('delete', 'stop'):
                with self.subTest(backend=backend, kind=kind), TemporaryDirectory() as directory:
                    records, cancellation = self.stores(backend, Path(directory))
                    initial = (CancellationTarget('queued', queue_id=MESSAGE) if kind == 'delete'
                               else CancellationTarget('running', turn_id='turn'))
                    live = initial
                    now = 100
                    effects_seen = []

                    def press(op):
                        nonlocal live
                        self.assertEqual(records.paused(THREAD), kind == 'stop')
                        effects_seen.append(op.kind)
                        live = (CancellationTarget('absent') if kind == 'delete'
                                else CancellationTarget('finished', turn_id='turn', turn_status='interrupted'))

                    def prepare(op, requires_pause):
                        pause = StopPause(THREAD, REQUEST, now) if requires_pause else None
                        cancellation.prepare(op, pause)

                    effects = SimpleNamespace(locate=lambda: live, open_chat=lambda: None, title=lambda: 'Chat',
                                              prepare=prepare, press=press, save=cancellation.finish)
                    clock = SimpleNamespace(time=lambda: now)
                    operation = submit(REQUEST, THREAD, kind, cancellation,
                                       lambda key: CancellationAvailability(kind=kind), lambda key: live,
                                       lambda key: None, clock.time, lambda: 'operation', self.fail)
                    advance_cancellation(operation, effects, cancellation, clock, nullcontext)
                    if kind == 'delete':
                        self.assertEqual(cancellation.load_operation(REQUEST).status, 'working')
                        now += 4
                        advance_cancellation(cancellation.load_operation(REQUEST),
                                             effects, cancellation, clock, nullcontext)
                    expected = 'deleted' if kind == 'delete' else 'stopped'
                    self.assertEqual(cancellation.load_operation(REQUEST).status, expected)
                    self.assertEqual(records.paused(THREAD), kind == 'stop')
                    self.assertIsNone(cancellation.barrier(THREAD))
                    self.assertEqual(effects_seen, [kind])

    def test_shared_stop_with_lost_ack_keeps_pause_and_does_not_press_again(self):
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), TemporaryDirectory() as directory:
                records, cancellation = self.stores(backend, Path(directory))
                live = CancellationTarget('running', turn_id='turn')
                now = 100
                presses = []

                def press(operation):
                    self.assertTrue(records.paused(THREAD))
                    presses.append(operation.operation_id)
                    raise TimeoutError('Stop acknowledgement lost')

                effects = SimpleNamespace(
                    locate=lambda: live, open_chat=lambda: None, title=lambda: 'Chat',
                    prepare=lambda op, pause: cancellation.prepare(op, StopPause(THREAD, REQUEST, now)),
                    press=press, save=cancellation.finish,
                )
                clock = SimpleNamespace(time=lambda: now)
                operation = submit(REQUEST, THREAD, 'stop', cancellation,
                                   lambda key: CancellationAvailability(kind='stop'), lambda key: live,
                                   lambda key: None, clock.time, lambda: 'operation', self.fail)
                with self.assertRaisesRegex(TimeoutError, 'acknowledgement lost'):
                    advance_cancellation(operation, effects, cancellation, clock, nullcontext)
                working = cancellation.load_operation(REQUEST)
                self.assertEqual(working.status, 'working')
                self.assertIsNone(cancellation.confirmation(THREAD, working.operation_id))
                advance_cancellation(working, effects, cancellation, clock, nullcontext)
                now += 31
                repair(records, clock)
                self.assertEqual(cancellation.load_operation(REQUEST).status, 'failed')
                self.assertTrue(records.paused(THREAD))
                self.assertIsNone(cancellation.barrier(THREAD))
                self.assertEqual(presses, ['operation'])

    def test_shared_reconciliation_keeps_unknown_until_late_history_arrives(self):
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), TemporaryDirectory() as directory:
                records, _ = self.stores(backend, Path(directory))
                now = 100
                matches = frozenset()
                observation = SimpleNamespace(
                    queued=lambda *args: frozenset(),
                    match_history=lambda *args: HistoryMatch(matches),
                    observe_status=lambda thread, turn: TurnObservation(turn, 'completed'),
                    removal_checkpoint=lambda *args: None,
                )
                clock = SimpleNamespace(time=lambda: now)

                self.assertEqual(reconcile(REQUEST, records, observation, clock), 'unknown')
                now += 15
                self.assertEqual(reconcile(REQUEST, records, observation, clock), 'unknown')
                self.assertEqual(records.recovery_state(REQUEST).status, 'outcome_unknown')
                repair(records, clock)
                self.assertEqual(records.evidence(REQUEST).phase, 'outcome_unknown')
                matches = frozenset({'late-turn'})
                self.assertEqual(reconcile(REQUEST, records, observation, clock, thread=THREAD), 'completed')
                evidence = records.evidence(REQUEST)
                self.assertEqual((evidence.phase, evidence.turn_id, evidence.queue_id),
                                 ('completed_group', 'late-turn', MESSAGE))
