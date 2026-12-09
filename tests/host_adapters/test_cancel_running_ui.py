import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('cancel_test',Path(__file__).resolve().parents[2]/'scripts/test-ui-cancel.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class RunningUITests(unittest.TestCase):
    def setUp(self):
        cycle = module.DesktopClient('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', root=module.ROOT)
        fixture = patch.object(module, 'cycle', cycle)
        fixture.start()
        self.addCleanup(fixture.stop)

    def check(self,window,status='inProgress'):
        with patch.object(module,'turn_status',return_value=status), \
             patch.object(module.cycle,'preset',return_value={'observation':{'windows':[window]}}) as preset, \
             patch.object(module,'write'),patch.object(module,'checkpoint'), \
             patch.object(module.time,'sleep'):
            module.require_running_ui('PANEL_CANCEL_TEST_RUN','turn')
            self.assertTrue(preset.call_args.args[1]['inspectOnly'])

    def test_requires_running_turn_marker_and_stop_in_focused_window(self):
        self.check({'focused':True,'markerFound':True,'stopButtons':1})

    def test_database_activity_alone_does_not_allow_more_messages(self):
        with self.assertRaisesRegex(RuntimeError,'no matching running UI'):
            self.check({'focused':True,'markerFound':False,'stopButtons':0})

    def test_completed_turn_does_not_allow_more_messages(self):
        with self.assertRaisesRegex(RuntimeError,'ended during UI inspection'):
            self.check({'focused':True,'markerFound':True,'stopButtons':1},'completed')

    def test_composer_preflight_preserves_draft_and_rejects_unknown_input(self):
        for lengths in ([18], [-1], [], [0, 0]):
            with self.subTest(lengths=lengths), patch.object(module.cycle,'preset',return_value={
                    'observation':{'windows':[{'focused':True,'composerTextLengths':lengths}]}}) as preset, \
                 patch.object(module,'write'):
                with self.assertRaisesRegex(RuntimeError,'No messages sent'):
                    module.require_empty_composer()
                self.assertTrue(preset.call_args.args[1]['inspectOnly'])

    def test_empty_composer_passes_preflight(self):
        with patch.object(module.cycle,'preset',return_value={
                'observation':{'windows':[{'focused':True,'composerTextLengths':[0]}]}}), \
             patch.object(module,'write'):
            module.require_empty_composer()

    def test_whitespace_only_composer_passes_without_clearing(self):
        with patch.object(module.cycle,'preset',return_value={
                'observation':{'windows':[{'focused':True,'composerTextLengths':[1],
                    'composerContentLengths':[0]}]}}) as preset, patch.object(module,'write'):
            module.require_empty_composer()
            preset.assert_called_once()
            self.assertTrue(preset.call_args.args[1]['inspectOnly'])
