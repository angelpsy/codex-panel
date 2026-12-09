from panel.bootstrap import container
from panel.adapters.outbound.preferences import PreferencesStore
from panel.modules.execution.application.storage import StaleExternalEffect
from pathlib import Path
from types import SimpleNamespace
import tempfile
from unittest.mock import Mock, patch

from fixtures.panel_runtime import SQLitePanelTestCase

class ManualModeTests(SQLitePanelTestCase):
    def exercise(self, failure=False, cancelling=False, paused=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/'.local/panel';data.mkdir(parents=True)
            cycle=SimpleNamespace(open_chat=Mock(),preset=Mock(),
                wait_settings=Mock(side_effect=RuntimeError('verification failed') if failure else None),
                require_idle=Mock(side_effect=AssertionError('busy chat must be allowed')))
            with self.using_panel(root=root, data=data), \
                 patch.object(container, 'DesktopClient', return_value=cycle):
                if cancelling:
                    with self.database.transaction() as tx:
                        tx.save_chat('chat', 'cancel', {})
                if paused:
                    with self.database.transaction() as tx:
                        tx.save_chat('chat', 'paused', {'reason': 'Stop'})
                records = self.app.runtime.work.records
                if failure or cancelling:
                    with self.assertRaises((RuntimeError,BlockingIOError)):self.app.commands.execution.controls.change_mode('chat','light')
                    self.assertIsNone(records.chat('chat', 'manual-mode'))
                else:
                    self.app.commands.execution.controls.change_mode('chat','light')
                    saved=records.chat('chat', 'manual-mode')
                    self.assertEqual((saved['model'],saved['effort']),('gpt-6.2-sol','medium'))
                    self.assertTrue(saved['revision'])
                    cycle.open_chat.assert_called_once()
                    cycle.wait_settings.assert_called_once_with(('gpt-6.2-sol','medium'))
                cycle.require_idle.assert_not_called()
                if cancelling:cycle.preset.assert_not_called()

    def test_busy_chat_can_switch_and_persist_confirmed_mode(self):self.exercise()
    def test_failed_switch_does_not_publish_preference(self):self.exercise(failure=True)
    def test_cancel_operation_prevents_conflicting_ui_switch(self):self.exercise(cancelling=True)

    def test_manual_switch_remains_available_on_pause(self):
        self.exercise(paused=True)

    def test_cancel_after_manual_intent_prevents_profile_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / '.local/panel'
            data.mkdir(parents=True)
            cycle = SimpleNamespace(open_chat=Mock(), preset=Mock(), wait_settings=Mock())
            original = PreferencesStore.check_manual_effect

            def check_after_cancel(store, intent, context):
                with store.database.transaction() as tx:
                    tx.save_chat(intent.thread, 'cancel', {'requestId': 'other', 'operationId': 'stop'})
                original(store, intent, context)

            with self.using_panel(root=root, data=data), \
                 patch.object(container, 'DesktopClient', return_value=cycle), \
                 patch.object(PreferencesStore, 'check_manual_effect', check_after_cancel):
                with self.assertRaises(StaleExternalEffect):
                    self.app.commands.execution.controls.change_mode('chat', 'light')
                cycle.preset.assert_not_called()
                self.assertIsNone(self.app.runtime.work.records.chat('chat', 'manual-mode'))
