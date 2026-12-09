"""The same read-model scenarios using SQLite and a detached in-memory adapter."""
from copy import deepcopy
import hashlib
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from panel.adapters.inbound.http_v3 import snapshot_v3
from panel.adapters.outbound.cancellation_service import CancellationService
from panel.adapters.outbound.codex_reader import DataUnavailable
from panel.adapters.outbound.sqlite_runtime import SQLiteRecords
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.entry.api import DesktopFreshness, PanelCapability, UnavailableReason
from panel.modules.chats.application import ChatMetadata, ChatQueries
from panel.modules.execution.application.execution_ports import HistoryMatch
from panel.presentation.read_model import PanelReadModel, SnapshotCache


class MemoryCapture:
    def __init__(self, rows, paused, active, cancelling):
        self.rows = deepcopy(rows)
        self.paused_threads = frozenset(paused)
        self.active_threads = frozenset(active)
        self.cancelling_threads = frozenset(cancelling)
        self.pins = ('chat',)
        self.revision = hashlib.sha256(repr((rows, paused, active, cancelling)).encode()).hexdigest()

    def keys(self):
        return reversed(self.rows)

    def request(self, key):
        return deepcopy(self.rows[key][0])

    def delivery(self, key):
        return deepcopy(self.rows[key][1])

    journal = delivery

    def cancellation(self, key):
        return deepcopy(self.rows[key][2])

    operation = cancellation

    def paused(self, thread):
        return thread in self.paused_threads


class ReadSnapshotContracts(unittest.TestCase):
    def test_same_projection_and_v3_contract_on_both_stores(self):
        expected_trace = None
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), TemporaryDirectory() as directory:
                trace = self.exercise(backend, Path(directory))
                if expected_trace is None:
                    expected_trace = trace
                else:
                    self.assertEqual(trace, expected_trace)

    def exercise(self, backend, root):
        fixture = {'paused': True, 'busy': True, 'online': False, 'ready': True, 'now': 100,
                   'queued': set(), 'runs': {}, 'active': False, 'cancelling': False}
        database = SQLiteStore(root / 'panel.sqlite')
        records = SQLiteRecords(database, root)
        if backend == 'sqlite':
            database.initialize()
            with database.transaction() as tx:
                tx.save_chat('chat', 'paused', {'reason': 'stop'})
                tx.save_metadata('pins', ['chat'])

        def seed(key, status, *, queue_id=None, phase=None, prompt=None):
            request = dict(requestId=key, threadId='chat', actionId='review', chatTitle='Chat', status=status)
            delivery = None if phase is None else dict(
                threadId='chat', queueId=queue_id, phase=phase, prompt=prompt, afterOrdinal=0,
                cancelMarker='[marker]')
            if queue_id is not None:
                fixture['queued'].add(queue_id)
            if backend == 'sqlite':
                with database.transaction() as tx:
                    tx.import_request(request, delivery, None)
            else:
                fixture['runs'][key] = request, delivery, None

        seed('waiting', 'waiting_for_chat')
        seed('unknown', 'outcome_unknown', phase='outcome_unknown', prompt='[marker] vanished')
        seed('queued', 'desktop_queued', queue_id='q', phase='desktop_queued', prompt='[marker] queued')
        seed('old-marker', 'desktop_queued', queue_id='old', phase='desktop_queued', prompt='x' * 80 + '[marker]')
        seed('read-error', 'desktop_queued', phase='desktop_queued', prompt='unavailable history')

        def check():
            if not fixture['online']:
                raise DataUnavailable(root, 'queue_1.sqlite', 'unavailable')

        def match_history(thread, prompt, after):
            if prompt == 'unavailable history':
                raise OSError('fixture did not return history')
            return HistoryMatch(frozenset())

        def threads(field):
            return ('chat',) if fixture[field] else ()

        capture = records.capture if backend == 'sqlite' else (
            lambda: MemoryCapture(fixture['runs'], threads('paused'), threads('active'), threads('cancelling')))
        directory = SimpleNamespace(
            recent_ids=lambda selection: ['chat'],
            metadata=lambda thread: ChatMetadata(thread, 'Chat', 'astra', 'medium'),
            active=lambda thread: fixture['busy'], queued=lambda thread: False,
        )
        chats = ChatQueries(directory, lambda: [], lambda thread: False)
        observation = SimpleNamespace(match_history=match_history,
                                      queued=lambda thread, ident: {ident} & fixture['queued'])

        def forbid_effect(*args, **kwargs):
            self.fail('Snapshot read attempted an external effect')

        cancels = CancellationService(records=None, query=forbid_effect, observation=observation,
                                      dispatch=forbid_effect, effects=forbid_effect, navigation=forbid_effect,
                                      clock=None, new_id=forbid_effect, check_barrier=True)
        model = PanelReadModel(
            cache=SnapshotCache(), check=check, modes=lambda: (), chats=chats.recent, actions=lambda: (),
            records=None, capture=capture, cancellation_view=cancels.view, title=lambda thread: 'Chat',
            readiness=lambda: dict(ready=fixture['ready'], code='host', message='status', checkedAt=90),
            now=lambda: fixture['now'], unavailable_error=DataUnavailable,
            recoverable_errors=(OSError,), logger=logging.getLogger(__name__),
        )
        trace = []

        def snapshot():
            result = model.snapshot()
            wire = snapshot_v3(result)
            if 'dataError' in wire:
                # Each adapter's test directory is different.
                wire['dataError']['path'] = '<database>'
            self.assertTrue({'desktop', 'commandAvailability', 'command_availability'}.isdisjoint(wire))
            trace.append((result.desktop, result.command_availability, wire))
            return result

        def reason(result, command, target='chat'):
            return next(item.reason for item in result.command_availability
                        if item.command == command and item.target_id == target)

        cold = snapshot()
        self.assertIs(cold.desktop.freshness, DesktopFreshness.UNOBSERVED)
        self.assertIsNone(cold.desktop.observed_at)
        self.assertEqual(cold.desktop.checked_at, 100)

        fixture.update(online=True, now=105)
        current = snapshot()
        self.assertIs(current.desktop.freshness, DesktopFreshness.FRESH)
        self.assertEqual(current.desktop.observed_at, 105)
        self.assertEqual(current.readiness.observed_at, 90)
        self.assertIs(reason(current, PanelCapability.LAUNCH_ACTION), UnavailableReason.QUEUE_PAUSED)
        self.assertIs(reason(current, PanelCapability.RELEASE_PAUSE), UnavailableReason.CHAT_BUSY)
        self.assertIsNone(reason(current, PanelCapability.SET_MODE))
        self.assertIsNone(reason(current, PanelCapability.CLEAR_PENDING))
        self.assertIsNone(reason(current, PanelCapability.DELETE_QUEUED, 'queued'))
        self.assertIs(reason(current, PanelCapability.STOP_RUNNING, 'queued'), UnavailableReason.NO_CANCELLATION_TARGET)
        self.assertIs(reason(current, PanelCapability.DELETE_QUEUED, 'old-marker'), UnavailableReason.DELETE_MARKER_UNAVAILABLE)
        self.assertIs(reason(current, PanelCapability.DELETE_QUEUED, 'read-error'), UnavailableReason.CANCEL_OBSERVATION_UNAVAILABLE)

        fixture.update(ready=False, now=110)
        without_controls = snapshot()
        self.assertIs(without_controls.desktop.freshness, DesktopFreshness.FRESH)
        self.assertEqual(without_controls.local_revision, current.local_revision)
        self.assertIs(reason(without_controls, PanelCapability.OPEN_CHAT), UnavailableReason.DESKTOP_CONTROLS_UNAVAILABLE)
        self.assertIsNone(reason(without_controls, PanelCapability.RECHECK_REQUEST, 'unknown'))

        fixture.update(online=False, now=115)
        stale = snapshot()
        self.assertIs(stale.desktop.freshness, DesktopFreshness.STALE)
        self.assertEqual((stale.desktop.observed_at, stale.desktop.checked_at), (110, 115))
        self.assertEqual(stale.content, without_controls.content)
        self.assertIs(reason(stale, PanelCapability.RECHECK_REQUEST, 'unknown'), UnavailableReason.STALE_DESKTOP_DATA)
        self.assertEqual(snapshot_v3(stale)['lastUpdatedAt'], 110)

        fixture.update(online=True, ready=True, now=118, active=True, cancelling=True)
        if backend == 'sqlite':
            with database.transaction() as tx:
                tx.save_session('chat', -1, {'anchor': 'waiting', 'phase': 'select', 'not_before': 0})
                tx.save_chat('chat', 'cancel', {'requestId': 'queued', 'operationId': 'cancel'})
        during_cancel = snapshot()
        self.assertNotEqual(during_cancel.local_revision, current.local_revision)
        self.assertIs(reason(during_cancel, PanelCapability.SET_MODE), UnavailableReason.CANCELLATION_IN_PROGRESS)
        self.assertIs(reason(during_cancel, PanelCapability.DELETE_QUEUED, 'queued'),
                      UnavailableReason.CANCELLATION_IN_PROGRESS)
        self.assertIs(reason(during_cancel, PanelCapability.RELEASE_PAUSE), UnavailableReason.QUEUE_PROCESSING)

        fixture.update(busy=False, paused=False, now=120, active=False, cancelling=False)
        if backend == 'sqlite':
            with database.transaction() as tx:
                session = tx.active_session('chat')
                tx.save_session('chat', session['revision'], dict(session, phase='done'))
                tx.remove_chat('chat', 'cancel')
                tx.remove_chat('chat', 'paused')
        recovered = snapshot()
        self.assertIs(recovered.desktop.freshness, DesktopFreshness.FRESH)
        self.assertEqual(recovered.desktop.observed_at, 120)
        self.assertIsNone(reason(recovered, PanelCapability.LAUNCH_ACTION))
        self.assertIsNone(reason(recovered, PanelCapability.RETRY_PENDING))
        return trace
