import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
from panel.adapters.inbound.http_v3 import run_v3
from fixtures.panel_runtime import SQLitePanelTestCase
from fixtures import infrastructure as services

from panel.modules.execution.domain.state import TERMINAL
from panel.adapters.outbound.commands import Scheduling
from panel.adapters.outbound.sqlite_runtime import SQLiteQueueAdministration
from panel.modules.chats.application import ChatMetadata, ChatView
from panel.modules.access.application import CommandContext, Principal
from panel.modules.execution.application.queue_commands import manage_pending


class PanelTests(SQLitePanelTestCase):
    def manage(self, thread, clear=False):
        scheduler = Scheduling(self.app.runtime.reap_workers, self.app.runtime.schedule, self.app.runtime.worker_active)
        return manage_pending(thread, clear, scheduler, SQLiteQueueAdministration(self.app.runtime.work.records))

    def test_pin_is_persisted_idempotently_and_can_be_removed(self):
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), patch.object(self.app.chats, 'get'):
            self.app.commands.chats.pin('old-chat',True)
            self.app.commands.chats.pin('old-chat',True)
            self.assertEqual(self.app.chats.pinned(),['old-chat'])
            with self.database.snapshot() as tx:
                self.assertEqual(tx.metadata('pins'), ['old-chat'])
            self.app.commands.chats.pin('old-chat',False)
            self.assertEqual(self.app.chats.pinned(),[])

    def test_desktop_reconciliation_distinguishes_completed_stopped_and_unknown(self):
        for outcome in ('completed','interrupted',None):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), patch.object(services.time,'time',side_effect=[100]+[120]*12):
                self.seed_request('r', {'threadId': 'chat', 'batchMode': True, 'queueId': 'q', 'prompt': 'exact',
                                        'afterOrdinal': 0, 'phase': 'needs_attention'},
                                  status='needs_attention', error='batch failure')
                def query(db,sql,args=()):
                    if 'queued_items' in sql:return []
                    if 'thread_items' in sql:
                        return [{'turn_id':'t','item_json':json.dumps({'type':'userMessage','content':[{'type':'text','text':'exact'}]})}] if outcome else []
                    return [{'status':outcome}]
                with patch.object(self.app.desktop_data, 'query',side_effect=query):
                    self.app.runtime.reconcile('r')
                    if outcome is None:
                        self.assertEqual(self.request('r')['status'],'needs_attention')
                        self.app.runtime.reconcile('r')
                expected='completed_group' if outcome=='completed' else 'failed_group' if outcome else 'outcome_unknown'
                self.assertEqual(self.request('r')['status'],expected)

    def test_request_still_in_desktop_queue_is_not_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), patch.object(self.app.desktop_data, 'query',return_value=[{'id':'q'}]):
            self.seed_request('r', {'batchMode': True, 'queueId': 'q'},
                              status='needs_attention', queueAbsentSince=1)
            self.app.runtime.reconcile('r')
            state = self.request('r')
            self.assertEqual(state['desktopStatus'],'queued')
            self.assertNotIn('queueAbsentSince',state)

    def test_clear_only_removes_unsent_panel_requests(self):
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)):
            for name,status in [('pending','waiting_for_chat'),('sent','desktop_queued'),('uncertain','needs_attention')]:
                self.seed_request(name, status=status)
            result=self.manage('chat',clear=True)
            self.assertEqual(result.cancelled, 1)
            self.assertEqual(self.request('pending')['status'],'cancelled')
            self.assertEqual(self.request('sent')['status'],'desktop_queued')
            self.assertEqual(self.request('uncertain')['status'],'needs_attention')

    def test_active_queue_cannot_be_cleared_or_started_twice(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), patch.object(services.subprocess,'Popen') as spawn:
            with (Path(tmp)/'thread-chat.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                self.assertFalse(self.manage('chat').started)
                with self.assertRaises(ValueError):self.manage('chat',clear=True)
                spawn.assert_not_called()

    def test_busy_chat_accepts_action_once(self):
        import io
        from unittest.mock import Mock
        tid='2bcaa6f8-00b4-5a3e-80bb-7d11b091a4fb'
        rid='913fbd25-8a6a-5ffe-9374-e65c3e7bef15'
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), \
             patch.object(self.app.desktop_data, 'check'), patch.object(self.app.runtime.executor, 'start', return_value=True) as spawn, \
             patch.object(self.app.chats, 'get',return_value=ChatView(ChatMetadata(tid, 'Busy chat'), busy=True)):
            def send():
                handler=object.__new__(self.app.handler)
                body=json.dumps({'threadId':tid,'requestId':rid,'actionId':'review-quality'}).encode()
                handler.path='/api/run';handler.headers={'Content-Length':str(len(body))}
                handler.rfile=io.BytesIO(body);handler.context=lambda **_:CommandContext(Principal.LOCAL_OPERATOR);handler.reply=Mock()
                handler.do_POST()
                return handler.reply.call_args.args[0]
            self.assertEqual(send(),202)
            self.assertEqual(send(),200)
            spawn.assert_called_once()
            request=self.request(rid)
            self.assertEqual(request['status'],'waiting_for_chat')
            self.assertTrue(request['prompt'])
            self.assertIn('execution',request['action'])

    def test_unknown_chat_is_rejected(self):
        with patch.object(self.app.desktop_data, 'query',return_value=[]):
            with self.assertRaisesRegex(ValueError,'Чат не найден'):self.app.chats.get('missing')
    def test_pending_queue_marks_chat_busy(self):
        with patch.object(self.app.desktop_data, 'query',side_effect=[[{'id':'test'}],[],[{'id':'queued'}]]):
            self.assertTrue(self.app.chats.get('test').busy)
    def test_unfinished_request_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp,self.using_panel(data=Path(tmp)):
            self.seed_request('run', {'phase': 'needs_attention', 'error': 'unknown outcome',
                                      'target': ['gpt-6-astra','xhigh']},
                              status='running', chatTitle='Test chat', prompt='Saved prompt')
            result=run_v3(self.app.queries.runs()[0])
            self.assertEqual(result['phase'],'needs_attention')
            self.assertTrue(result['hasPrompt'])
            self.assertNotIn('prompt', result)
            self.assertEqual(result['executionTarget'],['gpt-6-astra','xhigh'])
            self.assertEqual(result['chatTitle'],'Test chat')
            self.assertNotEqual(result['status'],'completed')

class RecoveryTests(SQLitePanelTestCase):
    def test_restored_interruption_is_terminal_even_with_old_worker_status(self):
        with tempfile.TemporaryDirectory() as tmp,self.using_panel(data=Path(tmp)):
            self.seed_request('run', {'phase': 'failed_restored', 'turnStatus': 'interrupted'},
                              status='needs_attention', chatTitle='Test chat', error='old worker error')
            result=run_v3(self.app.queries.runs()[0])
            self.assertIn(result['status'],TERMINAL)
            self.assertEqual(result['turnStatus'],'interrupted')

    def test_service_chats_filtered_before_limit_and_not_by_title(self):
        import sqlite3
        db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
        db.execute('create table threads(id text, archived int, source text, thread_source text, name text, recency_at_ms int, recency_at int, updated_at int)')
        for i in range(7):
            db.execute('insert into threads values(?,0,?,?,?,?,?,?)',(str(i),'vscode','user','Guardian review' if i==6 else 'Chat',i*1000,i,i))
        db.execute("insert into threads values('service',0,'subagent','guardian_review','Review',999999,999,999)")
        db.execute("insert into threads values('test',0,'vscode','agent_created_thread','Test',8000,8,8)")
        def query(database,sql,args=()):return [dict(r) for r in db.execute(sql,args)]
        with patch.object(self.app.desktop_data, 'query',side_effect=query),patch.object(self.app.chats, 'get',side_effect=lambda tid:tid):
            self.assertEqual(self.app.chats.recent(),['test','6','5','4','3'])
            with patch.object(self.app.chats, 'pinned',return_value=['0','2']):
                self.assertEqual(self.app.chats.recent(),['0','2','test','6','5'])
            with patch.object(self.app.chats, 'pinned',return_value=['service','missing','0']):
                self.assertEqual(self.app.chats.recent(),['0','test','6','5','4'])
        db.close()



class LegacyHistoryTests(SQLitePanelTestCase):
    def test_old_delivery_uses_common_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp, self.using_panel(data=Path(tmp)), patch.object(self.app.desktop_data, 'query',return_value=[]), patch.object(services.time,'time',side_effect=[100]+[120]*12):
            self.seed_request('old', {'threadId': 'chat', 'queueId': 'old-q', 'prompt': 'old prompt',
                                      'afterOrdinal': 0, 'phase': 'needs_attention', 'stoppedAtPhase': 'queued'},
                              status='needs_attention')
            self.app.runtime.reconcile('old')
            self.app.runtime.reconcile('old')
            self.assertEqual(self.request('old')['status'], 'outcome_unknown')
            self.assertFalse(self.app.runtime.schedule('chat'))
            self.assertEqual(self.app.runtime.reconcile('old'), 'unknown')
            self.assertEqual(self.request('old')['status'], 'outcome_unknown')
