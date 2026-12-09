import fcntl
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch,Mock
from panel.modules.chats.application import ChatMetadata, ChatView
from panel.modules.access.application import CommandContext, Principal
from panel.entry.api import DependencyError, PanelContent, Readiness, Snapshot
from panel.adapters.inbound.http_v3 import run_v3, snapshot_v3
from fixtures.panel_runtime import SQLitePanelTestCase
from fixtures import infrastructure as services
class AvailabilityTests(SQLitePanelTestCase):
    def test_missing_database_recovers_without_restart_and_preserves_last_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp,self.using_panel(codex_home=Path(tmp)), \
             patch.object(self.app.queries.cache,'last_good',None),patch.object(self.app.queries.cache,'last_database_error',None), \
             patch.object(self.app.queries, 'actions',return_value=[]),patch.object(self.app.chats, 'recent',return_value=[ChatView(ChatMetadata('chat', 'Chat'))]), \
             patch.object(self.app.queries, 'runs',return_value=[]),patch.object(self.app.queries, 'readiness',return_value={'ready':True}), \
             patch.object(services.time,'sleep'):
            pending=snapshot_v3(self.app.queries.snapshot())
            self.assertTrue(pending['connected']);self.assertFalse(pending['dataReady'])
            self.assertEqual(pending['dataError']['database'],'state_5.sqlite')
            self.assertFalse((Path(tmp)/'state_5.sqlite').exists())
            for name,table in [('state_5.sqlite','threads'),('thread_history_1.sqlite','thread_turns'),('queue_1.sqlite','queued_items')]:
                with sqlite3.connect(Path(tmp)/name) as db:db.execute('create table '+table+'(id text)')
            ready=snapshot_v3(self.app.queries.snapshot());self.assertTrue(ready['dataReady'])
            (Path(tmp)/'queue_1.sqlite').unlink()
            stale=snapshot_v3(self.app.queries.snapshot())
            self.assertFalse(stale['dataReady']);self.assertEqual(stale['chats'],ready['chats'])
            self.assertTrue(ready['dataReady'])
            with sqlite3.connect(Path(tmp)/'queue_1.sqlite') as db:db.execute('create table queued_items(id text)')
            self.assertTrue(snapshot_v3(self.app.queries.snapshot())['dataReady'])

    def test_degraded_api_is_successful_http_response(self):
        handler=object.__new__(self.app.handler);handler.path='/api/state';handler.context=lambda:CommandContext(Principal.LOCAL_OPERATOR);handler.reply=Mock()
        snapshot = Snapshot('epoch', 1, PanelContent(), Readiness(False, 'offline', 'Offline'),
                            dependency_error=DependencyError('queue', 'path', 'offline'))
        with patch.object(self.app.queries, 'snapshot',return_value=snapshot):handler.do_GET()
        handler.reply.assert_called_once_with(200, snapshot_v3(snapshot))

class RecoveryTests(SQLitePanelTestCase):
    def test_abandoned_delivery_is_not_reset_for_resending(self):
        self.seed_request('r', {'threadId': 'chat', 'phase': 'queued', 'prompt': 'exact',
                                'queueId': 'q', 'afterOrdinal': 1}, status='running')
        self.app.runtime.repair()
        self.assertEqual(self.request('r')['status'], 'needs_attention')
        with self.database.snapshot() as tx:
            journal = tx.delivery('r')
        self.assertEqual((journal['phase'], journal['prompt'], journal['queueId']),
                         ('needs_attention', 'exact', 'q'))

    def test_recovers_when_attention_journal_was_written_before_request_summary(self):
        journal = {'threadId': 'chat', 'phase': 'needs_attention', 'prompt': 'exact',
                   'queueId': 'q', 'afterOrdinal': 1, 'error': 'Delivery requires reconciliation'}
        self.seed_request('r', journal, status='running')
        self.app.runtime.repair()
        self.assertEqual(self.request('r')['status'], 'needs_attention')
        with self.database.snapshot() as tx:
            self.assertEqual(tx.delivery('r'), journal)

    def test_live_worker_and_deliberate_pause_are_preserved(self):
        self.seed_request('r', {'phase': 'queued'}, status='running')
        with self.database.transaction() as tx:
            tx.save_chat('chat', 'paused', {'reason': 'user stop'})
        with (self.app.settings.data/'thread-chat.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.app.runtime.repair()
        self.assertEqual(self.request('r')['status'], 'running')
        self.assertTrue(self.app.runtime.work.records.paused('chat'))

    def test_pending_requests_wait_for_dependencies_before_dispatch(self):
        self.seed_request('r')
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.runtime, 'readiness', return_value=False) as health, \
             patch.object(self.app.runtime.executor, 'start', return_value=True) as spawn:
            self.app.runtime.recovery_tick()
            spawn.assert_not_called()
            health.return_value = True
            self.app.runtime.recovery_tick()
            spawn.assert_called_once()
