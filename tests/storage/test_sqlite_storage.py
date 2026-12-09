from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.modules.execution.application.storage import StorageConflict
from panel.modules.execution.domain.state import WAITING

REQUEST = dict(requestId='r', threadId='t', actionId='review', status=WAITING, prompt='original')
INTENT = dict(requestId='r', threadId='t', phase='enqueueing', prompt='exact message', afterOrdinal=9)


class SQLiteStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SQLiteStore(Path(directory.name) / 'panel.sqlite')
        self.store.initialize()

    def admit(self):
        with self.store.transaction() as tx:
            tx.admit(REQUEST)

    def test_panel_capture_keeps_local_records_pins_and_pause_at_one_revision(self):
        from panel.adapters.outbound.sqlite_runtime import SQLiteRecords

        self.admit()
        records = SQLiteRecords(self.store, self.store.path.parent)
        before = records.capture()
        with self.store.transaction() as tx:
            tx.prepare_delivery('r', 0, INTENT)
            tx.save_metadata('pins', ['t'])
            tx.save_chat('t', 'paused', {'reason': 'Stop'})
        after = records.capture()
        self.assertEqual(before.request('r')['status'], WAITING)
        self.assertIsNone(before.delivery('r'))
        self.assertEqual(before.pins, ())
        self.assertFalse(before.paused('t'))
        self.assertEqual(after.request('r')['status'], 'enqueueing')
        self.assertEqual(after.delivery('r')['afterOrdinal'], 9)
        self.assertEqual(after.pins, ('t',))
        self.assertTrue(after.paused('t'))
        self.assertNotEqual(before.revision, after.revision)
        self.assertEqual(after.revision, records.capture().revision)

    def test_manual_intent_pins_revision_until_confirmation(self):
        from panel.adapters.outbound.legacy_records import LegacyProfileCodec
        from panel.adapters.outbound.preferences import PreferencesStore
        from panel.modules.execution.application.storage import ManualProfileIntent
        from panel.modules.execution.domain.execution import ManualPreference

        preferences = PreferencesStore(None, None, None, self.store)
        selection = LegacyProfileCodec.decode({'model': 'sol', 'effort': 'medium'})
        intent = ManualProfileIntent('t', 'old-intent', selection)
        preferences.prepare_manual(intent)
        with self.store.transaction() as tx:
            self.assertEqual(tx.chat('t', 'manual-intent')['operationId'], intent.operation_id)
            self.assertIsNone(tx.chat('t', 'manual-mode'))
            tx.confirm_manual('t', None, {'model': 'astra', 'effort': 'high', 'revision': 'newer'})
        with self.assertRaises(StorageConflict):
            preferences.confirm_manual(intent, ManualPreference(selection.profile, intent.operation_id))
        with self.store.snapshot() as tx:
            self.assertEqual(tx.chat('t', 'manual-mode')['revision'], 'newer')
            self.assertEqual(tx.chat('t', 'manual-intent')['operationId'], intent.operation_id)

    def test_parallel_readers_and_writers_share_panel_database_access(self):
        start = threading.Barrier(8)

        def exercise(slot):
            store = SQLiteStore(self.store.path)
            start.wait(timeout=5)
            for index in range(100):
                if slot % 2:
                    with store.transaction() as tx:
                        tx.save_metadata(f'writer-{slot}', index)
                else:
                    with store.snapshot() as tx:
                        value = tx.metadata(f'writer-{slot + 1}')
                        if value is not None:
                            self.assertIn(value, range(100))

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(exercise, slot) for slot in range(8)]
            for future in futures:
                future.result(timeout=10)
        with self.store.snapshot() as tx:
            self.assertEqual([tx.metadata(f'writer-{slot}') for slot in (1, 3, 5, 7)], [99] * 4)

    def test_concurrent_admission_commits_one_original_snapshot_and_work_item(self):
        barrier = threading.Barrier(2)

        def accept():
            barrier.wait(timeout=5)
            with self.store.transaction() as tx:
                return tx.admit(REQUEST)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [executor.submit(accept) for _ in range(2)]
            self.assertEqual(sorted(future.result(timeout=5) for future in results), [False, True])

        with self.store.transaction() as tx:
            self.assertFalse(tx.admit(dict(REQUEST, prompt='new catalog')))
            with self.assertRaises(StorageConflict):
                tx.admit(dict(REQUEST, threadId='another'))
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request('r'), REQUEST)
            self.assertEqual(tx.work_keys(), ['r'])
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)

    def test_admission_rollback_leaves_neither_request_nor_work(self):
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.store.transaction() as tx:
                tx.admit(REQUEST)
                raise RuntimeError('rollback')
        with self.store.snapshot() as tx:
            self.assertIsNone(tx.request('r'))
            self.assertEqual(tx.work_keys(), [])

    def test_worker_crash_before_intent_commit_leaves_request_safe_to_schedule(self):
        self.admit()
        src = Path(__file__).resolve().parents[2] / 'backend/src'
        script = """
import os
import sys
sys.path.insert(0, sys.argv[1])
from panel.adapters.outbound.sqlite_store import SQLiteStore
with SQLiteStore(sys.argv[2]).transaction() as tx:
    tx.prepare_delivery('r', 0, {'requestId':'r','threadId':'t','phase':'enqueueing',
                                 'prompt':'test','afterOrdinal':0})
    os._exit(19)
"""
        child = subprocess.run([sys.executable, '-B', '-c', script, str(src), str(self.store.path)],
                               capture_output=True, timeout=5)
        self.assertEqual(child.returncode, 19, child.stderr)
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request_revision('r'), 0)
            self.assertIsNone(tx.delivery('r'))
            self.assertEqual(tx.work_keys(), ['r'])

    def test_committed_intent_survives_crash_and_stale_receipt_rejected(self):
        self.admit()
        with self.store.transaction() as tx:
            tx.prepare_delivery('r', 0, INTENT)
        reopened = SQLiteStore(self.store.path)
        with reopened.snapshot() as tx:
            self.assertEqual(tx.delivery('r'), INTENT)
            self.assertEqual(tx.request('r')['status'], 'enqueueing')
            self.assertEqual(tx.work_keys(), [])
        receipt = dict(INTENT, phase='desktop_queued', queueId='native')
        with reopened.transaction() as tx:
            with self.assertRaises(StorageConflict):
                tx.prepare_delivery('r', 1, INTENT)
            with self.assertRaises(StorageConflict):
                tx.record_delivery('r', 0, receipt)
            tx.record_delivery('r', 1, receipt)
        with reopened.snapshot() as tx:
            self.assertEqual(tx.delivery('r'), receipt)
            self.assertEqual(tx.request('r')['status'], 'desktop_queued')

    def test_stop_prepare_is_atomic_and_failed_stop_leaves_pause(self):
        self.admit()
        operation = dict(requestId='r', threadId='t', operationId='op', kind='stop',
                         status='requested', expected={'turnId': 'running'})
        with self.store.transaction() as tx:
            tx.begin_cancellation(operation)
        working = dict(operation, status='working')
        pause = {'reason': 'user stop'}
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as tx:
                tx.prepare_cancellation(working, pause)
                raise RuntimeError('rollback')
        with self.store.snapshot() as tx:
            self.assertEqual(tx.cancellation('r'), operation)
            self.assertIsNone(tx.chat('t', 'paused'))
        with self.store.transaction() as tx:
            tx.prepare_cancellation(working, pause)
            with self.assertRaises(StorageConflict):
                tx.finish_cancellation(dict(working, operationId='stale', status='failed'))
            tx.finish_cancellation(dict(working, status='failed'))
        with self.store.snapshot() as tx:
            self.assertEqual(tx.chat('t', 'paused'), pause)
            self.assertIsNone(tx.chat('t', 'cancel'))
            self.assertEqual(tx.cancellation('r')['status'], 'failed')

    def test_manual_preference_uses_compare_and_swap(self):
        with self.store.transaction() as tx:
            tx.confirm_manual('t', None, {'model': 'sol', 'effort': 'medium', 'revision': 'new'})
            with self.assertRaises(StorageConflict):
                tx.confirm_manual('t', None, {'revision': 'stale'})
        with self.store.snapshot() as tx:
            self.assertEqual(tx.chat('t', 'manual-mode')['revision'], 'new')
