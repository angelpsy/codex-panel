import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / 'scripts/test-ui-queue-cycle.py'
spec = importlib.util.spec_from_file_location('cycle', path)
cycle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cycle)

class DispatchTests(unittest.TestCase):
    def call_with_status(self, status):
        return patch.object(Path, 'read_text', return_value=json.dumps(status))

    def test_open_uses_the_same_thread_as_queue(self):
        with patch.object(cycle.subprocess, 'run') as run, patch.object(cycle.time, 'sleep'):
            cycle.open_test_chat()
            self.assertEqual(run.call_args.args[0], ['/usr/bin/open', 'codex://threads/' + cycle.THREAD])

    def test_matching_ui_verification(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run') as run, \
             self.call_with_status({'version':7,'requestId':'test-id','preset':'review','phase':'verified_ui'}):
            ack = cycle.preset('review')
            self.assertEqual(ack['phase'], 'verified_ui')
            self.assertEqual(run.call_args.args[0][-2:], ['review','test-id'])

    def test_dispatch_is_not_ui_success(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run'), \
             patch.object(cycle.time, 'monotonic', side_effect=[0,0,11]), \
             patch.object(cycle.time, 'sleep'), \
             self.call_with_status({'version':3,'requestId':'test-id','preset':'review','phase':'dispatched'}):
            with self.assertRaisesRegex(TimeoutError, 'did not verify'):
                cycle.preset('review')

    def test_ping_does_not_require_ui_verification(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run'), \
             self.call_with_status({'version':7,'requestId':'test-id','preset':'ping','phase':'dispatched'}):
            cycle.preset('ping')

    def test_old_ping_requires_reload(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run'), \
             self.call_with_status({'version':3,'requestId':'test-id','preset':'ping','phase':'dispatched'}):
            with self.assertRaisesRegex(RuntimeError, 'Reload Config'):
                cycle.preset('ping')

    def test_reported_error(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run'), \
             self.call_with_status({'requestId':'test-id','preset':'review','phase':'failed','detail':'Missing loader'}):
            with self.assertRaisesRegex(RuntimeError, 'Missing loader'):
                cycle.preset('review')

    def test_old_ack_is_not_success(self):
        with patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle.subprocess, 'run'), \
             patch.object(cycle.time, 'monotonic', side_effect=[0,0,11]), \
             patch.object(cycle.time, 'sleep'), \
             self.call_with_status({'requestId':'old-id','preset':'review','phase':'dispatched'}):
            with self.assertRaisesRegex(TimeoutError, 'No matching'):
                cycle.preset('review')

    def test_prompt_is_user_message(self):
        rows=[('wrong',json.dumps({'type':'agentMessage','text':'marker'})),
              ('correct',json.dumps({'type':'userMessage','content':[{'type':'text','text':'marker'}]}))]
        with patch.object(cycle,'query',return_value=rows):
            self.assertEqual(cycle.find_turn('marker',0),'correct')


class CycleTargetTests(unittest.TestCase):
    def test_navigation_precedes_each_model_change(self):
        self.exercise_restore(cycle.BASELINE, {'model':'GPT-6 Astra','effort':'Medium','level':2})

    def test_any_starting_model_returns_to_astra_medium(self):
        for original, captured in [
            (('gpt-6.2-sol','low'), {'model':'GPT-6.2 Sol','effort':'Low','level':1}),
            (('future-model','high'), {'model':'Future Model','effort':'High','level':5}),
        ]:
            with self.subTest(original=original):self.exercise_restore(original, captured)

    def exercise_restore(self, original, captured):
        active = 'another-chat'
        opened = []

        def navigate():
            nonlocal active
            active = cycle.THREAD
            opened.append(active)

        def apply(name, values=None):
            if name != 'ping':
                self.assertEqual(active, cycle.THREAD)
            if name == 'restore':self.assertEqual(values,{'model':'GPT-6 Astra','effort':'Medium','level':2})
            return {'preset': name, 'phase': 'verified_ui', 'observation': captured}

        def completed_turn(*args, **kwargs):
            # Simulate the desktop displaying another chat when the answer ends.
            nonlocal active
            active = 'another-chat'
            return 'turn-id', 'completed'

        def query(database, sql, args=()):
            if 'max(rollout_ordinal)' in sql:
                return [(5,)]
            return [(json.dumps({'type':'agentMessage','text':'PANEL_ONE_BUTTON_OK_test-id'}),)]

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(cycle, 'RUNTIME', Path(tmp)), \
             patch.object(cycle.uuid, 'uuid4', return_value='test-id'), \
             patch.object(cycle, 'settings', side_effect=[original, cycle.REVIEW, cycle.REVIEW]), \
             patch.object(cycle, 'require_idle'), patch.object(cycle, 'verify_no_other_turns'), \
             patch.object(cycle, 'preset', side_effect=apply), \
             patch.object(cycle, 'open_test_chat', side_effect=navigate), \
             patch.object(cycle, 'wait_settings'), patch.object(cycle, 'resume_if_paused'), \
             patch.object(cycle, 'wait_turn', side_effect=completed_turn), \
             patch.object(cycle, 'query', side_effect=query), \
             patch.object(cycle.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')) as send:
            cycle.run()
            self.assertEqual(opened, [cycle.THREAD, cycle.THREAD])
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[0][1:4], ['queue', '--thread', cycle.THREAD])
            self.assertEqual(json.loads((Path(tmp)/'ui-cycle.json').read_text())['phase'], 'completed')

    def test_navigation_failure_never_switches_or_sends(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(cycle, 'RUNTIME', Path(tmp)), \
             patch.object(cycle, 'settings', return_value=cycle.BASELINE), \
             patch.object(cycle, 'require_idle'), \
             patch.object(cycle, 'preset') as preset, \
             patch.object(cycle, 'open_test_chat', side_effect=RuntimeError('Navigation failed')), \
             patch.object(cycle, 'query', return_value=[(5,)]), \
             patch.object(cycle.subprocess, 'run') as send:
            with self.assertRaisesRegex(RuntimeError, 'Navigation failed'):
                cycle.run()
            preset.assert_called_once_with('ping')
            send.assert_not_called()
            journal=json.loads((Path(tmp)/'ui-cycle.json').read_text())
            self.assertEqual(journal['stoppedAtPhase'], 'opening')
            self.assertEqual(journal['phase'], 'needs_attention')

if __name__ == '__main__':
    unittest.main()

class AlreadyExtraHighTests(unittest.TestCase):
    def run_case(self, outcome='completed', final_settings=None):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'settings',side_effect=[cycle.REVIEW,final_settings or cycle.REVIEW,cycle.REVIEW]), \
             patch.object(cycle,'require_idle'), \
             patch.object(cycle,'verify_no_other_turns'), \
             patch.object(cycle,'preset',return_value={'phase':'verified_ui'}) as preset, \
             patch.object(cycle,'open_test_chat') as navigate, \
             patch.object(cycle,'wait_settings'), patch.object(cycle,'resume_if_paused'), \
             patch.object(cycle,'wait_turn',return_value=('turn-id',outcome)), \
             patch.object(cycle,'query',side_effect=lambda db,sql,args=(): [(5,)] if 'max(rollout_ordinal)' in sql else [(json.dumps({'type':'agentMessage','text':'Review result'}),)]), \
             patch.object(cycle.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='',stderr='')) as send:
            if outcome!='completed' or final_settings:
                with self.assertRaises(RuntimeError):cycle.run('Review prompt')
            else:cycle.run('Review prompt')
            self.assertEqual([c.args[0] for c in preset.call_args_list],['ping','review'] if final_settings else ['ping','review','restore'])
            self.assertEqual(navigate.call_count,1 if final_settings else 2)
            self.assertEqual(send.call_count,1)
            journal=json.loads((Path(tmp)/'ui-cycle.json').read_text())
            self.assertEqual(journal['original'],list(cycle.REVIEW))
            self.assertEqual('restoreAcknowledgement' in journal,not bool(final_settings))
            self.assertEqual(journal['restoreTarget'],list(cycle.BASELINE))
            return journal

    def test_review_from_extra_high_restores_medium(self):
        self.assertEqual(self.run_case()['phase'],'completed')

    def test_interrupted_review_restores_medium(self):
        self.assertEqual(self.run_case(outcome='interrupted')['phase'],'failed_restored')

    def test_user_change_is_not_overwritten(self):
        self.assertEqual(self.run_case(final_settings=cycle.BASELINE)['phase'],'needs_attention')


class QueueObservationTests(unittest.TestCase):
    def test_not_started_reports_desktop_queue_after_one_minute(self):
        with patch.object(cycle.time,'monotonic',side_effect=[0,0,0,61]), \
             patch.object(cycle,'settings',return_value=cycle.REVIEW), \
             patch.object(cycle,'find_turn',return_value=None):
            with self.assertRaisesRegex(TimeoutError,'has not started'):
                cycle.wait_turn('prompt',0,timeout=3600)

    def test_running_callback_identifies_exact_turn(self):
        calls=[]
        with patch.object(cycle,'settings',return_value=cycle.REVIEW), \
             patch.object(cycle,'find_turn',return_value='matched-turn'), \
             patch.object(cycle,'query',return_value=[('completed',)]):
            result=cycle.wait_turn('prompt',0,on_started=calls.append)
        self.assertEqual(calls,['matched-turn'])
        self.assertEqual(result,('matched-turn','completed'))

class ResumeQueueTests(unittest.TestCase):
    def test_configured_model_is_passed_to_hammerspoon(self):
        config={'model':'gpt-6.2-sol','effort':'medium','ui':{'model':'GPT-6.2 Sol','effort':'Medium','level':2}}
        with patch.object(cycle,'REVIEW'), patch.object(cycle,'REVIEW_UI'), patch.object(cycle,'preset') as preset:
            cycle.configure_execution(config)
            cycle.apply_review()
            self.assertEqual(cycle.REVIEW,('gpt-6.2-sol','medium'))
            preset.assert_called_once_with('restore',config['ui'])

    def test_resume_uses_saved_model_even_after_config_changes(self):
        state={'threadId':cycle.THREAD,'queueId':'q','phase':'needs_attention','stoppedAtPhase':'queued',
               'prompt':'p','afterOrdinal':4,'target':['gpt-6.2-sol','medium'],
               'targetUI':{'model':'GPT-6.2 Sol','effort':'Medium','level':2}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'REVIEW',cycle.REVIEW), patch.object(cycle,'REVIEW_UI',cycle.REVIEW_UI), \
             patch.object(cycle,'find_turn',return_value=None), \
             patch.object(cycle,'query',side_effect=[[('q',)],[]]), \
             patch.object(cycle,'preset') as preset, patch.object(cycle,'open_test_chat'), \
             patch.object(cycle,'wait_settings') as wait,patch.object(cycle,'finish_queued'):
            (Path(tmp)/'ui-cycle.json').write_text(json.dumps(state))
            cycle.resume_existing()
            preset.assert_any_call('restore',state['targetUI'])
            wait.assert_called_once_with(('gpt-6.2-sol','medium'))

    def test_saved_model_is_never_replaced_with_current_preset(self):
        state={'target':['another-model','medium'],'threadId':cycle.THREAD,'queueId':'q','phase':'needs_attention','stoppedAtPhase':'queued'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'preset') as preset:
            (Path(tmp)/'ui-cycle.json').write_text(json.dumps(state))
            with self.assertRaisesRegex(RuntimeError,'Saved request model'):
                cycle.resume_existing()
            preset.assert_not_called()

    def test_slow_resume_scan_is_allowed_to_finish(self):
        status={'version':7,'requestId':'test-id','preset':'resume_queue','phase':'verified_ui'}
        with patch.object(cycle.uuid,'uuid4',return_value='test-id'), \
             patch.object(cycle.subprocess,'run'), \
             patch.object(cycle.time,'monotonic',side_effect=[0,20]), \
             patch.object(Path,'read_text',return_value=json.dumps(status)):
            self.assertEqual(cycle.preset('resume_queue'),status)

    def test_delivered_request_finishes_without_resending_or_switching_to_review(self):
        state={'target':list(cycle.REVIEW),'threadId':cycle.THREAD,'queueId':'queue-id','phase':'needs_attention','stoppedAtPhase':'queued','prompt':'existing prompt','afterOrdinal':4}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'find_turn',return_value='exact-turn'), \
             patch.object(cycle,'settings',return_value=cycle.REVIEW), \
             patch.object(cycle,'verify_no_other_turns') as verify, \
             patch.object(cycle,'preset') as preset,patch.object(cycle,'open_test_chat') as navigate, \
             patch.object(cycle,'finish_queued') as finish, \
             patch.object(cycle.subprocess,'run') as send:
            (Path(tmp)/'ui-cycle.json').write_text(json.dumps(state))
            cycle.resume_existing()
            verify.assert_called_once_with(4,'exact-turn')
            preset.assert_called_once_with('ping')
            navigate.assert_not_called()
            send.assert_not_called()
            finish.assert_called_once()

    def test_recovery_refuses_concurrent_turns(self):
        state={'target':list(cycle.REVIEW),'threadId':cycle.THREAD,'queueId':'q','phase':'needs_attention','stoppedAtPhase':'queued','prompt':'p','afterOrdinal':4}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'find_turn',return_value='exact-turn'), \
             patch.object(cycle,'verify_no_other_turns',side_effect=RuntimeError('Concurrent turns')), \
             patch.object(cycle,'preset') as preset:
            (Path(tmp)/'ui-cycle.json').write_text(json.dumps(state))
            with self.assertRaisesRegex(RuntimeError,'Concurrent'):
                cycle.resume_existing()
            preset.assert_not_called()

    def test_resume_existing_never_enqueues_again(self):
        state={'target':list(cycle.REVIEW),'threadId':cycle.THREAD,'queueId':'queue-id','phase':'needs_attention','stoppedAtPhase':'queued','prompt':'existing prompt','afterOrdinal':4}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cycle,'RUNTIME',Path(tmp)), \
             patch.object(cycle,'find_turn',return_value=None), \
             patch.object(cycle,'query',side_effect=[[('queue-id',)],[]]), \
             patch.object(cycle,'preset'),patch.object(cycle,'open_test_chat'), \
             patch.object(cycle,'wait_settings'),patch.object(cycle,'finish_queued') as finish, \
             patch.object(cycle.subprocess,'run') as send:
            (Path(tmp)/'ui-cycle.json').write_text(json.dumps(state))
            cycle.resume_existing()
            finish.assert_called_once()
            self.assertEqual(finish.call_args.args[0]['prompt'],'existing prompt')
            send.assert_not_called()

    def test_foreign_queue_message_prevents_resume(self):
        with patch.object(cycle,'find_turn',return_value=None), \
             patch.object(cycle,'query',return_value=[('ours',),('other',)]), \
             patch.object(cycle,'preset') as preset:
            with self.assertRaisesRegex(RuntimeError,'other messages'):
                cycle.resume_if_paused({'prompt':'p','afterOrdinal':0,'queueId':'ours'},lambda *a,**kw:None)
            preset.assert_not_called()

    def test_existing_turn_never_clicks_resume(self):
        with patch.object(cycle,'find_turn',return_value='turn'),patch.object(cycle,'preset') as preset:
            cycle.resume_if_paused({'prompt':'p','afterOrdinal':0},lambda *a,**kw:None)
            preset.assert_not_called()
