import importlib.util,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('panel',Path(__file__).resolve().parents[1]/'src/server.py')
panel=importlib.util.module_from_spec(spec);spec.loader.exec_module(panel)
class PanelTests(unittest.TestCase):
    def test_pin_is_persisted_idempotently_and_can_be_removed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), patch.object(panel,'chat'):
            panel.set_pinned('old-chat',True)
            panel.set_pinned('old-chat',True)
            self.assertEqual(panel.pinned_chats(),['old-chat'])
            self.assertEqual(json.loads((Path(tmp)/'pinned-chats.json').read_text()),['old-chat'])
            panel.set_pinned('old-chat',False)
            self.assertEqual(panel.pinned_chats(),[])

    def test_desktop_reconciliation_distinguishes_completed_stopped_and_deleted(self):
        for outcome in ('completed','interrupted',None):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), patch.object(panel.time,'time',side_effect=[100,111,112,113]):
                path=Path(tmp)/'r/request.json';path.parent.mkdir()
                panel.atomic(path,{'threadId':'chat','status':'needs_attention','error':'batch failure'})
                panel.atomic(path.parent/'ui-cycle.json',{'threadId':'chat','batchMode':True,'queueId':'q','prompt':'exact','afterOrdinal':0,'phase':'needs_attention'})
                def query(db,sql,args=()):
                    if 'queued_items' in sql:return []
                    if 'thread_items' in sql:
                        return [{'turn_id':'t','item_json':json.dumps({'type':'userMessage','content':[{'type':'text','text':'exact'}]})}] if outcome else []
                    return [{'status':outcome}]
                with patch.object(panel,'query',side_effect=query):
                    panel.reconcile_desktop_request(path)
                    if outcome is None:
                        self.assertEqual(json.loads(path.read_text())['status'],'needs_attention')
                        panel.reconcile_desktop_request(path)
                expected='completed_group' if outcome=='completed' else 'failed_group' if outcome else 'cancelled'
                self.assertEqual(json.loads(path.read_text())['status'],expected)

    def test_request_still_in_desktop_queue_is_not_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), patch.object(panel,'query',return_value=[{'id':'q'}]):
            path=Path(tmp)/'r/request.json';path.parent.mkdir()
            panel.atomic(path,{'threadId':'chat','status':'needs_attention','queueAbsentSince':1})
            panel.atomic(path.parent/'ui-cycle.json',{'batchMode':True,'queueId':'q'})
            panel.reconcile_desktop_request(path)
            state=json.loads(path.read_text())
            self.assertEqual(state['desktopStatus'],'queued')
            self.assertNotIn('queueAbsentSince',state)

    def test_clear_only_removes_unsent_panel_requests(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)):
            for name,status in [('pending','waiting_for_chat'),('sent','desktop_queued'),('uncertain','needs_attention')]:
                path=Path(tmp)/name/'request.json';path.parent.mkdir()
                panel.atomic(path,{'threadId':'chat','status':status})
            result=panel.manage_pending('chat',clear=True)
            self.assertEqual(result,{'cancelled':1})
            self.assertEqual(json.loads((Path(tmp)/'pending/request.json').read_text())['status'],'cancelled')
            self.assertEqual(json.loads((Path(tmp)/'sent/request.json').read_text())['status'],'desktop_queued')
            self.assertEqual(json.loads((Path(tmp)/'uncertain/request.json').read_text())['status'],'needs_attention')

    def test_active_queue_cannot_be_cleared_or_started_twice(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), patch.object(panel.subprocess,'Popen') as spawn:
            with (Path(tmp)/'thread-chat.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                self.assertFalse(panel.manage_pending('chat')['started'])
                with self.assertRaises(ValueError):panel.manage_pending('chat',clear=True)
                spawn.assert_not_called()

    def test_worker_dispatches_desktop_queue_without_waiting_for_idle(self):
        from unittest.mock import Mock
        cycle=Mock(); batch_module=Mock()
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), \
             patch.object(panel.importlib.util,'spec_from_file_location'), \
             patch.object(panel.importlib.util,'module_from_spec',side_effect=[cycle,batch_module]), \
             patch.object(panel,'chat') as chat:
            path=Path(tmp)/'request.json'
            panel.atomic(path,{'threadId':'target','prompt':'saved prompt','status':'waiting_for_chat'})
            panel.worker(path)
            batch_module.run.assert_called_once_with(panel.ROOT,Path(tmp),'target',cycle,panel.CLI)
            chat.assert_not_called()
            cycle.run.assert_not_called()

    def test_busy_chat_accepts_action_once(self):
        import io
        from unittest.mock import Mock
        tid='2bcaa6f8-00b4-5a3e-80bb-7d11b091a4fb'
        rid='913fbd25-8a6a-5ffe-9374-e65c3e7bef15'
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel,'DATA',Path(tmp)), \
             patch.object(panel,'runs',return_value=[{'status':'running','threadId':tid}]), \
             patch.object(panel,'chat',return_value={'title':'Busy chat','status':'busy'}), \
             patch.object(panel.subprocess,'Popen') as spawn:
            def send():
                handler=object.__new__(panel.Handler)
                body=json.dumps({'threadId':tid,'requestId':rid,'actionId':'review-quality'}).encode()
                handler.path='/api/run';handler.headers={'Content-Length':str(len(body))}
                handler.rfile=io.BytesIO(body);handler.authorized=lambda:True;handler.same_origin=lambda:True;handler.reply=Mock()
                handler.do_POST()
                return handler.reply.call_args.args[0]
            self.assertEqual(send(),202)
            self.assertEqual(send(),200)
            spawn.assert_called_once()
            request=json.loads((Path(tmp)/rid/'request.json').read_text())
            self.assertEqual(request['status'],'waiting_for_chat')
            self.assertTrue(request['prompt'])
            self.assertIn('execution',request['action'])

    def test_unknown_chat_is_rejected(self):
        with patch.object(panel,'query',return_value=[]):
            with self.assertRaisesRegex(ValueError,'Чат не найден'):panel.chat('missing')
    def test_pending_queue_marks_chat_busy(self):
        with patch.object(panel,'query',side_effect=[[{'id':'test'}],[],[{'id':'queued'}]]):
            self.assertEqual(panel.chat('test')['status'],'busy')
    def test_unfinished_request_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'DATA',Path(tmp)):
            p=Path(tmp)/'run';p.mkdir()
            panel.atomic(p/'request.json',{'status':'running','chatTitle':'Test chat','prompt':'Saved prompt'})
            panel.atomic(p/'ui-cycle.json',{'phase':'needs_attention','error':'unknown outcome','target':['gpt-6-astra','xhigh']})
            result=panel.runs()[0]
            self.assertEqual(result['phase'],'needs_attention')
            self.assertEqual(result['prompt'],'Saved prompt')
            self.assertEqual(result['executionTarget'],['gpt-6-astra','xhigh'])
            self.assertEqual(result['chatTitle'],'Test chat')
            self.assertNotEqual(result['status'],'completed')

class RecoveryTests(unittest.TestCase):
    def test_restored_interruption_is_terminal_even_with_old_worker_status(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'DATA',Path(tmp)):
            p=Path(tmp)/'run';p.mkdir()
            panel.atomic(p/'request.json',{'status':'needs_attention','chatTitle':'Test chat','error':'old worker error'})
            panel.atomic(p/'ui-cycle.json',{'phase':'failed_restored','turnStatus':'interrupted'})
            result=panel.runs()[0]
            self.assertIn(result['status'],panel.TERMINAL_RUNS)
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
        with patch.object(panel,'query',side_effect=query),patch.object(panel,'chat',side_effect=lambda tid:tid):
            self.assertEqual(panel.recent_chats(),['test','6','5','4','3'])
            with patch.object(panel,'pinned_chats',return_value=['0','2']):
                self.assertEqual(panel.recent_chats(),['0','2','test','6','5'])
            with patch.object(panel,'pinned_chats',return_value=['service','missing','0']):
                self.assertEqual(panel.recent_chats(),['0','test','6','5','4'])
        db.close()

class ResumeEndpointTests(unittest.TestCase):
    def test_repeated_resume_request_starts_only_one_worker(self):
        import io
        tid='2bcaa6f8-00b4-5a3e-80bb-7d11b091a4fb'
        rid='913fbd25-8a6a-5ffe-9374-e65c3e7bef15'
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'DATA',Path(tmp)), \
             patch.object(panel.subprocess,'Popen') as spawn:
            p=Path(tmp)/rid;p.mkdir()
            panel.atomic(p/'request.json',{'requestId':rid,'threadId':tid,'status':'needs_attention','prompt':'existing'})
            panel.atomic(p/'ui-cycle.json',{'phase':'needs_attention','stoppedAtPhase':'queued','queueId':'existing-queue'})
            def call():
                from unittest.mock import Mock
                handler=object.__new__(panel.Handler)
                body=json.dumps({'threadId':tid,'requestId':rid}).encode()
                handler.path='/api/resume';handler.headers={'Content-Length':str(len(body))}
                handler.rfile=io.BytesIO(body);handler.authorized=lambda:True;handler.same_origin=lambda:True;handler.reply=Mock()
                handler.do_POST();return handler.reply.call_args.args[0]
            self.assertEqual(call(),202)
            self.assertEqual(call(),409)
            spawn.assert_called_once()
            self.assertIn('--resume-worker',spawn.call_args.args[0])

class RemovedQueueTests(unittest.TestCase):
    def fixture(self, root):
        p=root/'.local/panel/request';p.mkdir(parents=True)
        panel.atomic(p/'request.json',{'status':'needs_attention','threadId':'chat'})
        panel.atomic(p/'ui-cycle.json',{'phase':'needs_attention','stoppedAtPhase':'queued','threadId':'chat','queueId':'queue','prompt':'exact prompt'})
        return p/'request.json'

    def test_deleted_message_is_cancelled_after_two_observations(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'ROOT',Path(tmp)), \
             patch.object(panel,'query',return_value=[]),patch.object(panel.time,'time',side_effect=[100,105,111]):
            p=self.fixture(Path(tmp))
            panel.reconcile_removed_request(p)
            self.assertEqual(json.loads(p.read_text())['status'],'needs_attention')
            panel.reconcile_removed_request(p)
            self.assertEqual(json.loads(p.read_text())['status'],'needs_attention')
            panel.reconcile_removed_request(p)
            self.assertEqual(json.loads(p.read_text())['status'],'cancelled')
            self.assertTrue((p.parent/'removed-queue-before.json').exists())

    def test_existing_queue_or_running_turn_keeps_block(self):
        for rows in ([[{'id':'queue'}]],[[],[{'turn_id':'active'}]]):
            with self.subTest(rows=rows), tempfile.TemporaryDirectory() as tmp,patch.object(panel,'ROOT',Path(tmp)), \
                 patch.object(panel,'query',side_effect=rows):
                p=self.fixture(Path(tmp));panel.reconcile_removed_request(p)
                self.assertEqual(json.loads(p.read_text())['status'],'needs_attention')
                self.assertNotIn('queueAbsentSince',json.loads(p.read_text()))

    def test_message_that_started_is_never_cancelled(self):
        rows=[[],[],[{'item_json':json.dumps({'type':'userMessage','content':[{'type':'text','text':'exact prompt'}]})}]]
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'ROOT',Path(tmp)),patch.object(panel,'query',side_effect=rows):
            p=self.fixture(Path(tmp));panel.reconcile_removed_request(p)
            self.assertEqual(json.loads(p.read_text())['status'],'needs_attention')
