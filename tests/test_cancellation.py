import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('cancellation',Path(__file__).resolve().parents[1]/'src/cancellation.py')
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
        self.rp,self.jp,self.cp=self.service.paths(RID)
        self.marker='[CP:'+RID+']';self.prompt=self.marker+'\nReview'
        module.write(self.rp,dict(requestId=RID,threadId=TID,status='desktop_queued'))
        module.write(self.jp,dict(threadId=TID,queueId='q',prompt=self.prompt,afterOrdinal=0,cancelMarker=self.marker))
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
        module.write(self.data/('thread-'+TID+'-paused.json'),{})
        self.assertEqual(self.service.view(RID)['cancelKind'],'delete')

    def test_running_request_offers_stop_and_completed_offers_neither(self):
        self.started()
        self.assertEqual(self.service.view(RID)['cancelKind'],'stop')
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("update thread_turns set status='completed'")
        self.assertNotIn('cancelKind',self.service.view(RID))

    def test_delete_never_becomes_stop_when_request_starts(self):
        expected=self.service.locate(RID)
        module.write(self.cp,dict(operationId=OID,status='working',expected=expected,expiresAt=10**12))
        self.service.guard(RID,OID)
        self.started()
        with self.assertRaisesRegex(ValueError,'изменил состояние'):self.service.guard(RID,OID)

    def test_guard_rejects_newer_active_turn(self):
        self.started();expected=self.service.locate(RID)
        module.write(self.cp,dict(operationId=OID,status='working',expected=expected,expiresAt=10**12))
        with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("insert into thread_turns values (?,'other','inProgress',2)",(TID,))
        with self.assertRaises(ValueError):self.service.guard(RID,OID)

    def test_duplicate_submit_starts_one_worker(self):
        with patch.object(module.subprocess,'Popen') as spawn:
            first=self.service.submit(RID,TID,'delete')
            self.assertEqual(self.service.submit(RID,TID,'delete'),first)
            spawn.assert_called_once()
        self.assertTrue((self.data/('thread-'+TID+'-cancel.json')).exists())

    def test_old_prompt_without_visible_marker_is_not_deleted(self):
        j=module.read(self.jp);j.pop('cancelMarker');j['prompt']='long prompt '*30+'[Codex Panel request: '+RID+']';module.write(self.jp,j)
        self.assertNotIn('cancelKind',self.service.view(RID))
        with self.assertRaisesRegex(ValueError,'Старый запрос'):self.service.submit(RID,TID,'delete')

    def test_wrong_chat_and_expired_guard_are_rejected(self):
        with self.assertRaises(ValueError):self.service.submit(RID,RID,'delete')
        module.write(self.cp,dict(operationId=OID,status='working',expected=self.service.locate(RID),expiresAt=0))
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
        with patch.object(module.subprocess,'Popen'):self.service.submit(RID,TID,kind)
        calls=[]
        def preset(name,values):
            calls.append(name)
            self.service.guard(RID,values['operationId'],'unique_title' if hidden_marker else 'marker')
            if fail_ui:raise RuntimeError('UI missing')
            if kind=='stop':
                self.assertTrue((self.data/('thread-'+TID+'-paused.json')).exists())
                with sqlite3.connect(self.home/'thread_history_1.sqlite') as db:db.execute("update thread_turns set status='interrupted'")
            else:
                with sqlite3.connect(self.home/'queue_1.sqlite') as db:db.execute('delete from queued_items')
        cycle=SimpleNamespace(open_test_chat=Mock(),preset=preset)
        fake_spec=SimpleNamespace(loader=SimpleNamespace(exec_module=lambda m:None))
        ticks=[0.0]
        with patch.object(module.importlib.util,'spec_from_file_location',return_value=fake_spec), \
             patch.object(module.importlib.util,'module_from_spec',return_value=cycle), \
             patch.object(module.time,'monotonic',side_effect=lambda:ticks[0]), \
             patch.object(module.time,'sleep',side_effect=lambda t:ticks.__setitem__(0,ticks[0]+t)):
            self.service.run(RID)
        self.assertEqual(calls,['stop_turn' if kind=='stop' else 'delete_queue'])
        self.assertFalse((self.data/('thread-'+TID+'-cancel.json')).exists())
        return module.read(self.cp)

    def test_confirmed_delete_updates_sidecar_without_overwriting_worker_journal(self):
        journal=module.read(self.jp)
        self.assertEqual(self.run_operation('delete')['status'],'deleted')
        self.assertEqual(module.read(self.jp),journal)

    def test_stop_persists_pause_and_never_resumes_or_restores(self):
        self.assertEqual(self.run_operation('stop')['status'],'stopped')
        self.assertTrue((self.data/('thread-'+TID+'-paused.json')).exists())

    def test_uncertain_stop_keeps_pause_and_reports_failure(self):
        result=self.run_operation('stop',fail_ui=True)
        self.assertEqual(result['status'],'failed')
        self.assertTrue((self.data/('thread-'+TID+'-paused.json')).exists())

    def title_guard(self):
        self.started()
        with sqlite3.connect(self.home/'state_5.sqlite') as db:
            db.execute('create table threads(id text,name text)')
            db.execute('insert into threads values (?,?)',(TID,'Unique title'))
        module.write(self.cp,dict(operationId=OID,threadId=TID,kind='stop',uiTitle='Unique title',
            status='working',expected=self.service.locate(RID),expiresAt=10**12))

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
        self.title_guard();op=module.read(self.cp);op['kind']='delete';module.write(self.cp,op)
        with self.assertRaises(ValueError):self.service.guard(RID,OID,'unique_title')

    def test_stop_with_hidden_marker_keeps_remaining_queue_and_pause(self):
        self.assertEqual(self.run_operation('stop',hidden_marker=True)['status'],'stopped')
        with sqlite3.connect(self.home/'queue_1.sqlite') as db:
            self.assertEqual(db.execute('select id from queued_items').fetchall(),[('keep',)])
        self.assertTrue((self.data/('thread-'+TID+'-paused.json')).exists())
