import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / 'src/desktop.py'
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



if __name__ == '__main__':
    unittest.main()




class ResumeQueueTests(unittest.TestCase):
    def test_configured_model_is_passed_to_hammerspoon(self):
        config={'model':'gpt-6.2-sol','effort':'medium','ui':{'model':'GPT-6.2 Sol','effort':'Medium','level':2}}
        with patch.object(cycle,'REVIEW'), patch.object(cycle,'REVIEW_UI'), patch.object(cycle,'preset') as preset:
            cycle.configure_execution(config)
            cycle.apply_review()
            self.assertEqual(cycle.REVIEW,('gpt-6.2-sol','medium'))
            preset.assert_called_once_with('restore',config['ui'])



    def test_slow_resume_scan_is_allowed_to_finish(self):
        status={'version':7,'requestId':'test-id','preset':'resume_queue','phase':'verified_ui'}
        with patch.object(cycle.uuid,'uuid4',return_value='test-id'), \
             patch.object(cycle.subprocess,'run'), \
             patch.object(cycle.time,'monotonic',side_effect=[0,20]), \
             patch.object(Path,'read_text',return_value=json.dumps(status)):
            self.assertEqual(cycle.preset('resume_queue'),status)
