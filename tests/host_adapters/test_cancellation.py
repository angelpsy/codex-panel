from panel.adapters.outbound.request_state import read, write
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.adapters.outbound.sqlite_runtime import SQLiteRecords, SQLiteStepStore
from panel.modules.execution.domain.execution import DeliveryPhase
from panel.bootstrap import local_services

spec=importlib.util.spec_from_file_location('cancellation',Path(__file__).resolve().parents[2]/'src/cancellation.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
RID='11111111-1111-4111-8111-111111111111'
TID='22222222-2222-4222-8222-222222222222'
OID='33333333-3333-4333-8333-333333333333'

class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.data=self.root/'panel';self.home=self.root/'codex'
        self.home.mkdir();(self.data/RID).mkdir(parents=True)
        self.service=module.Service(self.root,self.data,self.home)
        self.rp,self.jp,self.cp=self.service.records.paths(RID)
        self.marker='[CP:'+RID+']';self.prompt=self.marker+'\nReview'
        write(self.rp,dict(requestId=RID,threadId=TID,status='desktop_queued'))
        write(self.jp,dict(threadId=TID,queueId='q',prompt=self.prompt,afterOrdinal=0,cancelMarker=self.marker))
        with sqlite3.connect(self.home/'queue_1.sqlite') as db:
            db.execute('create table queued_items(id text,thread_id text)');db.execute('insert into queued_items values (?,?)',('q',TID))
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:
            db.executescript('create table thread_items(thread_id text,turn_id text,item_json text,rollout_ordinal integer); create table thread_turns(thread_id text,turn_id text,status text,rollout_ordinal integer);')

    def started(self,status='inProgress'):
        with sqlite3.connect(self.home/'queue_1.sqlite') as db:db.execute('delete from queued_items')
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:
            db.execute('insert into thread_items values (?,?,?,1)',(TID,'turn',json.dumps({'type':'userMessage','content':[{'type':'text','text':self.prompt}]})))
            db.execute('insert into thread_turns values (?,?,?,1)',(TID,'turn',status))

    def test_queued_request_can_be_deleted_including_with_pause_marker(self):
        write(self.data/('thread-'+TID+'-paused.json'),{})
        self.assertEqual(self.service.view(RID)['cancelKind'],'delete')

    def test_running_request_offers_stop_and_completed_offers_neither(self):
        self.started()
        self.assertEqual(self.service.view(RID)['cancelKind'],'stop')
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("update thread_turns set status='completed'")
        self.assertNotIn('cancelKind',self.service.view(RID))

    def test_delete_never_becomes_stop_when_request_starts(self):
        expected={'kind': 'queued', 'queueId': 'q'}
        write(self.cp,dict(operationId=OID,status='working',expected=expected,expiresAt=10**12))
        self.service.guard(RID,OID)
        self.started()
        with self.assertRaisesRegex(ValueError,'изменил состояние'):self.service.guard(RID,OID)

    def test_ambiguous_history_cannot_be_used_as_a_stop_target(self):
        self.started()
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:
            db.execute("insert into thread_items select thread_id,'later',item_json,2 from thread_items")
            db.execute("insert into thread_turns values (?,'later','inProgress',2)",(TID,))
        self.assertEqual(self.service.locate(RID).kind, 'unknown')
        self.assertNotIn('cancelKind', self.service.view(RID))

    def test_guard_rejects_newer_active_turn(self):
        self.started();expected={'kind': 'running', 'turnId': 'turn'}
        write(self.cp,dict(operationId=OID,status='working',expected=expected,expiresAt=10**12))
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("insert into thread_turns values (?,'other','inProgress',2)",(TID,))
        with self.assertRaises(ValueError):self.service.guard(RID,OID)

    def use_sqlite(self):
        self.database = SQLiteStore(self.root / 'test.sqlite')
        self.database.initialize()
        with self.database.transaction() as tx:
            tx.import_request(dict(read(self.rp), actionId='review'), read(self.jp), None)
        self.enqueue = Mock(return_value=True)
        self.service = local_services.build_cancellation(self.root, self.data, self.home, self.database,
                                                         enqueue=self.enqueue, navigation=nullcontext)

    def chat_state(self, kind):
        with self.database.snapshot() as tx:
            return tx.chat(TID, kind)

    def test_duplicate_submit_starts_one_worker(self):
        self.use_sqlite()
        first = self.service.submit(RID, TID, 'delete')
        self.assertEqual(self.service.submit(RID, TID, 'delete'), first)
        self.enqueue.assert_called_once()
        self.assertIsNotNone(self.chat_state('cancel'))

    def test_old_prompt_without_visible_marker_is_not_deleted(self):
        j=read(self.jp);j.pop('cancelMarker');j['prompt']='long prompt '*30+'[Codex Panel request: '+RID+']';write(self.jp,j)
        self.use_sqlite()
        self.assertNotIn('cancelKind',self.service.view(RID))
        with self.assertRaisesRegex(ValueError,'Старый запрос'):self.service.submit(RID,TID,'delete')

    def test_wrong_chat_and_expired_guard_are_rejected(self):
        with self.assertRaises(ValueError):self.service.submit(RID,RID,'delete')
        write(self.cp,dict(operationId=OID,status='working',expected={'kind': 'queued', 'queueId': 'q'},expiresAt=0))
        with self.assertRaises(ValueError):self.service.guard(RID,OID)

    def run_operation(self, kind, fail_ui=False, hidden_marker=False):
        from types import SimpleNamespace
        from unittest.mock import Mock
        (self.root/'.local').mkdir(exist_ok=True)
        with sqlite3.connect(self.home/'state_5.sqlite') as db:
            db.execute('create table threads(id text,name text)');db.execute('insert into threads values (?,?)',(TID,'Test chat'))
        if kind=='stop':self.started()
        if hidden_marker:
            with sqlite3.connect(self.home/'queue_1.sqlite') as db:db.execute('insert into queued_items values (?,?)',('keep',TID))
        self.use_sqlite()
        self.service.submit(RID, TID, kind)
        calls=[]
        def preset(name,values):
            calls.append(name)
            self.service.guard(RID,values['operationId'],'unique_title' if hidden_marker else 'marker')
            if fail_ui:raise RuntimeError('UI missing')
            if kind=='stop':
                self.assertIsNotNone(self.chat_state('paused'))
                with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("update thread_turns set status='interrupted'")
            else:
                with sqlite3.connect(self.home/'queue_1.sqlite') as db:db.execute('delete from queued_items')
        cycle=SimpleNamespace(open_chat=Mock(),preset=preset)
        import time
        now = time.time()
        with patch.object(local_services, 'DesktopClient', return_value=cycle), \
             patch.object(local_services.time, 'time', side_effect=lambda: now):
            for _ in range(30):
                self.service.run(RID)
                if self.service.records.operation(RID)['status'] in ('deleted', 'stopped', 'failed'):
                    break
                now += 0.25
        self.assertEqual(calls,['stop_turn' if kind=='stop' else 'delete_queue'])
        self.assertIsNone(self.chat_state('cancel'))
        return self.service.records.operation(RID)

    def test_confirmed_delete_updates_sidecar_without_overwriting_worker_journal(self):
        journal=read(self.jp)
        self.assertEqual(self.run_operation('delete')['status'],'deleted')
        self.assertEqual(self.service.records.journal(RID), journal)
        with self.database.snapshot() as tx:
            self.assertEqual(tx.pending(TID), [])
        store = SQLiteStepStore(SQLiteRecords(self.database, self.data), TID)
        self.assertEqual(store.journals([RID])[RID].phase, DeliveryPhase.CANCELLED)

    def test_stop_persists_pause_and_never_resumes_or_restores(self):
        self.assertEqual(self.run_operation('stop')['status'],'stopped')
        self.assertIsNotNone(self.chat_state('paused'))

    def test_uncertain_stop_keeps_pause_and_reports_failure(self):
        result=self.run_operation('stop',fail_ui=True)
        self.assertEqual(result['status'],'failed')
        self.assertIsNotNone(self.chat_state('paused'))

    def title_guard(self):
        self.started()
        with sqlite3.connect(self.home/'state_5.sqlite') as db:
            db.execute('create table threads(id text,name text)')
            db.execute('insert into threads values (?,?)',(TID,'Unique title'))
        write(self.cp,dict(operationId=OID,threadId=TID,kind='stop',uiTitle='Unique title',
            status='working',expected={'kind': 'running', 'turnId': 'turn'},expiresAt=10**12))

    def test_unique_title_guard_supports_virtualized_message(self):
        self.title_guard()
        self.assertTrue(self.service.guard(RID,OID,'unique_title'))

    def test_duplicate_or_renamed_title_prevents_stop(self):
        self.title_guard()
        with sqlite3.connect(self.home/'state_5.sqlite') as db:
            db.execute('insert into threads values (?,?)',(RID,'Unique title'))
        with self.assertRaisesRegex(ValueError,'не уникален'):self.service.guard(RID,OID,'unique_title')
        with sqlite3.connect(self.home/'state_5.sqlite') as db:
            db.execute('delete from threads where id=?',(RID,));db.execute("update threads set name='Renamed'")
        with self.assertRaises(ValueError):self.service.guard(RID,OID,'unique_title')

    def test_title_guard_still_rejects_next_running_turn(self):
        self.title_guard()
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:
            db.execute("update thread_turns set status='completed'")
            db.execute("insert into thread_turns values (?,'next','inProgress',2)",(TID,))
        with self.assertRaisesRegex(ValueError,'изменил состояние'):self.service.guard(RID,OID,'unique_title')

    def test_delete_cannot_use_title_instead_of_marker(self):
        self.title_guard();op=read(self.cp);op['kind']='delete';write(self.cp,op)
        with self.assertRaises(ValueError):self.service.guard(RID,OID,'unique_title')

    def test_stop_with_hidden_marker_keeps_remaining_queue_and_pause(self):
        self.assertEqual(self.run_operation('stop',hidden_marker=True)['status'],'stopped')
        with sqlite3.connect(self.home/'queue_1.sqlite') as db:
            self.assertEqual(db.execute('select id from queued_items').fetchall(),[('keep',)])
        self.assertIsNotNone(self.chat_state('paused'))
