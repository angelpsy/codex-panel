import fcntl
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch,Mock
from test_panel import panel
spec=importlib.util.spec_from_file_location('recovery',Path(__file__).resolve().parents[1]/'src/recovery.py')
recovery=importlib.util.module_from_spec(spec);spec.loader.exec_module(recovery)

class AvailabilityTests(unittest.TestCase):
    def test_missing_database_recovers_without_restart_and_preserves_last_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(panel,'HOME',Path(tmp)), \
             patch.object(panel,'LAST_GOOD',None),patch.object(panel,'LAST_DATABASE_ERROR',None), \
             patch.object(panel,'actions',return_value=[]),patch.object(panel,'recent_chats',return_value=[{'id':'chat'}]), \
             patch.object(panel,'runs',return_value=[]),patch.object(panel,'readiness',return_value={'ready':True}), \
             patch.object(panel.time,'sleep'):
            pending=panel.panel_state()
            self.assertTrue(pending['connected']);self.assertFalse(pending['dataReady'])
            self.assertEqual(pending['dataError']['database'],'state_5.sqlite')
            self.assertFalse((Path(tmp)/'state_5.sqlite').exists())
            for name,table in [('state_5.sqlite','threads'),('thread_history_1.sqlite','thread_turns'),('queue_1.sqlite','queued_items')]:
                with sqlite3.connect(Path(tmp)/name) as db:db.execute('create table '+table+'(id text)')
            ready=panel.panel_state();self.assertTrue(ready['dataReady'])
            (Path(tmp)/'queue_1.sqlite').unlink()
            stale=panel.panel_state()
            self.assertFalse(stale['dataReady']);self.assertEqual(stale['chats'],ready['chats'])
            self.assertTrue(ready['dataReady'])
            with sqlite3.connect(Path(tmp)/'queue_1.sqlite') as db:db.execute('create table queued_items(id text)')
            self.assertTrue(panel.panel_state()['dataReady'])

    def test_degraded_api_is_successful_http_response(self):
        handler=object.__new__(panel.Handler);handler.path='/api/state';handler.authorized=lambda:True;handler.reply=Mock()
        with patch.object(panel,'panel_state',return_value={'connected':True,'dataReady':False}):handler.do_GET()
        self.assertEqual(handler.reply.call_args.args[0],200)

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.data=Path(self.tmp.name);self.rp=self.data/'r/request.json';self.rp.parent.mkdir()
        panel.atomic(self.rp,dict(requestId='r',threadId='chat',status='running'))
        self.jp=self.rp.parent/'ui-cycle.json'
        panel.atomic(self.jp,dict(threadId='chat',phase='queued',prompt='exact',queueId='q',afterOrdinal=1))

    def test_abandoned_delivery_is_not_reset_for_resending(self):
        recovery.repair(self.data,panel.atomic)
        self.assertEqual(json.loads(self.rp.read_text())['status'],'needs_attention')
        j=json.loads(self.jp.read_text());self.assertEqual(j['phase'],'needs_attention');self.assertEqual(j['prompt'],'exact');self.assertEqual(j['queueId'],'q')

    def test_recovers_when_attention_journal_was_written_before_request_summary(self):
        journal = panel.read(self.jp)
        journal.update(phase='needs_attention', error='Delivery requires reconciliation')
        panel.atomic(self.jp, journal)
        recovery.repair(self.data, panel.atomic)
        self.assertEqual(panel.read(self.rp)['status'], 'needs_attention')
        self.assertEqual(panel.read(self.jp), journal)

    def test_live_worker_and_deliberate_pause_are_preserved(self):
        pause=self.data/'thread-chat-paused.json';panel.atomic(pause,{'reason':'user stop'})
        with (self.data/'thread-chat.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            recovery.repair(self.data,panel.atomic)
        self.assertEqual(json.loads(self.rp.read_text())['status'],'running')
        self.assertTrue(pause.exists())

    def test_abandoned_stop_stays_paused_without_retry(self):
        cp=self.rp.parent/'cancel.json'
        panel.atomic(cp,dict(status='working',kind='stop',operationId='op',createdAt=0))
        panel.atomic(self.data/'thread-chat-cancel.json',dict(operationId='op'))
        recovery.repair(self.data,panel.atomic)
        self.assertEqual(json.loads(cp.read_text())['status'],'failed')
        self.assertTrue((self.data/'thread-chat-paused.json').exists())
        self.assertFalse((self.data/'thread-chat-cancel.json').exists())

    def test_pending_requests_wait_for_dependencies_and_are_dispatched_once(self):
        self.jp.unlink();panel.atomic(self.rp,dict(requestId='r',threadId='chat',status='waiting_for_chat'))
        with patch.object(panel,'DATA',self.data),patch.object(panel,'check_databases'),patch.object(panel,'WORKERS',{}), \
             patch.object(panel,'readiness',return_value={'ready':False}) as health,patch.object(panel.subprocess,'Popen') as spawn:
            panel.recovery_tick();spawn.assert_not_called()
            health.return_value={'ready':True};spawn.return_value.poll.return_value=None
            panel.recovery_tick();panel.recovery_tick();spawn.assert_called_once()

    def test_damaged_journal_does_not_hide_entire_panel(self):
        self.rp.write_text('{')
        with patch.object(panel,'DATA',self.data), self.assertLogs(panel.LOGGER):
            rows=panel.runs()
        self.assertEqual(rows[0]['status'],'needs_attention')
        self.assertIn('Не удалось прочитать',rows[0]['error'])
