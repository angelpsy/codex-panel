from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from panel.adapters.outbound.sqlite_migration import import_snapshot, snapshot_legacy
from panel.adapters.outbound.sqlite_store import SQLiteSessionStore, SQLiteStore
from panel.modules.access.application import AccessService
from panel.adapters.inbound.session_cookie import COOKIE
from panel.adapters.outbound.pairing import Credentials
from panel.bootstrap.local_services import build_access
from panel.adapters.outbound.run_records import RunRecords
from panel.bootstrap.container import build_application
from panel.bootstrap.settings import Settings


class SQLiteMigrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.legacy = self.root / 'panel'
        self.legacy.mkdir()
        self.snapshot = self.root / 'snapshot'
        self.db = self.root / 'panel.sqlite'

    def write(self, name, value):
        path = self.legacy / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(value))

    def request(self, key, status, created):
        self.write(f'{key}/request.json', dict(requestId=key, threadId='chat', actionId='review',
                                               prompt='original prompt', status=status, createdAt=created))

    def test_import_keeps_actual_prompt_pins_pause_work_order_and_cookie_verifier(self):
        self.request('b', 'waiting_for_chat', 100)
        self.request('a', 'waiting_for_chat', 100)
        self.request('unknown', 'waiting_for_chat', 101)
        journal = dict(requestId='unknown', threadId='chat', phase='enqueueing',
                       prompt='actually sent\n\n[marker]', afterOrdinal=10)
        self.write('unknown/ui-cycle.json', journal)
        self.request('finished', 'completed', 102)
        historical = dict(journal, requestId='test-cycle', phase='completed', queueId='queue', turnId='turn')
        self.write('finished/ui-cycle.json', historical)
        self.write('thread-chat-paused.json', {'reason': 'stop'})
        self.write('thread-chat-manual-mode.json', {'revision': 'old', 'model': 'sol'})
        self.write('pinned-chats.json', ['chat', 'other'])
        fixture = SQLiteStore(self.root / 'pair-fixture.sqlite')
        fixture.initialize()
        pairing = build_access(fixture)
        token = pairing.redeem(pairing.issue())
        code = pairing.issue()
        with fixture.snapshot() as tx:
            self.write('pairing.json', tx.metadata('pairing'))
        archive = RunRecords(self.legacy)
        self.assertEqual(archive.request('finished')['status'], 'completed')
        self.assertEqual(archive.delivery('finished'), historical)
        self.assertTrue(archive.paused('chat'))
        original = (self.legacy / 'pairing.json').read_bytes()

        snapshot_legacy(self.legacy, self.snapshot)
        first = import_snapshot(self.snapshot, self.db)
        second = import_snapshot(self.snapshot, self.db)
        self.assertEqual(first, dict(second, repeated=False))
        self.assertTrue(second['repeated'])
        self.assertEqual(first['historical_delivery_aliases'], 1)
        self.assertEqual(first['unresolved_deliveries'], 1)
        store = SQLiteStore(self.db)
        with store.snapshot() as tx:
            self.assertEqual(tx.request_keys(), ['a', 'b', 'unknown', 'finished'])
            self.assertEqual(tx.work_keys(), ['a', 'b'])
            self.assertEqual(tx.delivery('unknown'), journal)
            self.assertEqual(tx.delivery('finished'), historical)
            self.assertEqual(tx.chat('chat', 'paused'), {'reason': 'stop'})
            self.assertEqual(tx.metadata('pins'), ['chat', 'other'])
        import time
        access = AccessService(SQLiteSessionStore(store), Credentials(), time.time)
        self.assertTrue(access.authorized(token))
        app = build_application(replace(Settings.local(), database=self.db, data=self.root / 'runtime'))
        handler = object.__new__(app.handler)
        handler.path = '/api/request/not-a-uuid'
        handler.headers = {'Cookie': COOKIE + '=' + token}
        handler.reply = Mock()
        handler.do_GET()
        handler.reply.assert_called_once_with(400, {'error': 'Некорректное поле id'})
        self.assertTrue(access.redeem(code))
        self.assertIsNone(access.redeem(code))
        self.assertEqual((self.legacy / 'pairing.json').read_bytes(), original)

    def test_active_sidecar_identity_mismatch_is_quarantined_not_scheduled(self):
        self.request('active', 'waiting_for_chat', 100)
        self.write('active/ui-cycle.json', dict(requestId='wrong', threadId='chat', phase='enqueueing'))
        snapshot_legacy(self.legacy, self.snapshot)
        report = import_snapshot(self.snapshot, self.db)
        self.assertEqual(report['quarantined'], {'request_or_sidecar': 1})
        self.assertEqual(report['candidate_work'], 0)
        with SQLiteStore(self.db).snapshot() as tx:
            self.assertIsNone(tx.request('active'))
            self.assertEqual(tx.conn.execute('SELECT count(*) FROM retained_files').fetchone()[0], 2)

    def test_modified_snapshot_is_rejected_before_creating_database(self):
        self.request('a', 'waiting_for_chat', 100)
        snapshot_legacy(self.legacy, self.snapshot)
        (self.snapshot / 'a/request.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'manifest'):
            import_snapshot(self.snapshot, self.db)
        self.assertFalse(self.db.exists())
