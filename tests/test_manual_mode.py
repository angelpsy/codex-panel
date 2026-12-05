import importlib.util
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch
import json

spec=importlib.util.spec_from_file_location('panel_manual_test',Path(__file__).resolve().parents[1]/'src/server.py')
panel=importlib.util.module_from_spec(spec);spec.loader.exec_module(panel)

class ManualModeTests(unittest.TestCase):
    def exercise(self, failure=False, cancelling=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/'.local/panel';data.mkdir(parents=True)
            target=data/'thread-chat-manual-mode.json'
            if cancelling:(data/'thread-chat-cancel.json').write_text('{}')
            cycle=SimpleNamespace(open_test_chat=Mock(),preset=Mock(),
                wait_settings=Mock(side_effect=RuntimeError('verification failed') if failure else None),
                require_idle=Mock(side_effect=AssertionError('busy chat must be allowed')))
            fake_spec=SimpleNamespace(loader=SimpleNamespace(exec_module=lambda _:None))
            with patch.object(panel,'ROOT',root),patch.object(panel,'DATA',data), \
                 patch.object(panel.importlib.util,'spec_from_file_location',return_value=fake_spec), \
                 patch.object(panel.importlib.util,'module_from_spec',return_value=cycle):
                if failure or cancelling:
                    with self.assertRaises((RuntimeError,ValueError)):panel.change_mode('chat','light')
                    self.assertFalse(target.exists())
                else:
                    panel.change_mode('chat','light')
                    saved=json.loads(target.read_text())
                    self.assertEqual((saved['model'],saved['effort']),('gpt-6.2-sol','medium'))
                    self.assertTrue(saved['revision'])
                    cycle.open_test_chat.assert_called_once()
                    cycle.wait_settings.assert_called_once_with(('gpt-6.2-sol','medium'))
                cycle.require_idle.assert_not_called()
                if cancelling:cycle.preset.assert_not_called()

    def test_busy_chat_can_switch_and_persist_confirmed_mode(self):self.exercise()
    def test_failed_switch_does_not_publish_preference(self):self.exercise(failure=True)
    def test_cancel_operation_prevents_conflicting_ui_switch(self):self.exercise(cancelling=True)
