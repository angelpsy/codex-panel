"""Read-only diagnostics preserve request and credential boundaries."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.diagnostics import inspect_panel


class DiagnosticsTests(unittest.TestCase):
    def test_sqlite_report_omits_private_payloads_and_keeps_database_unchanged(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'panel.sqlite'
            store = SQLiteStore(path)
            store.initialize()
            request = dict(requestId='request', threadId='thread', actionId='review',
                           status='waiting_for_chat', prompt='private-prompt')
            with store.transaction() as tx:
                tx.admit(request)
                tx.save_metadata('bearer', 'secret-bearer')
            before = path.read_bytes()
            report = inspect_panel(path)
            self.assertEqual(report['work'], [{'request_id': 'request', 'kind': 'advance'}])
            self.assertEqual(before, path.read_bytes())
            self.assertNotIn('private-prompt', json.dumps(report))
            self.assertNotIn('secret-bearer', json.dumps(report))

    def test_live_report_uses_freshness_and_read_model_reasons_and_ignores_stale_ui_files(self):
        from dataclasses import replace
        import fcntl
        from unittest.mock import patch

        from panel.adapters.outbound.runtime_status import DESKTOP_STATUS, UI_STATUS, runtime_directory, write_status
        from panel.bootstrap.settings import Settings
        from panel.entry.api import (CommandAvailability, DependencyError, DesktopFreshness,
                                     DesktopSample, PanelCapability, UnavailableReason)
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / 'panel.sqlite'
            SQLiteStore(database).initialize()
            directory = runtime_directory(database)
            directory.mkdir()
            settings = replace(Settings.local(), root=root, database=database)
            write_status(directory, DESKTOP_STATUS, {'observed_at': 105, 'untrusted': 'PRIVATE_PROMPT'})
            write_status(directory, UI_STATUS, {
                'owner': {'operation': 'queue', 'thread_id': 'chat', 'request_id': 'request',
                          'prompt': 'PRIVATE_PROMPT'},
                'waiting': 1, 'waiting_for_host_lock': False, 'stopping': False, 'checked_at': 110,
            })
            unavailable = SimpleNamespace(
                desktop=DesktopSample(DesktopFreshness.UNOBSERVED, checked_at=120),
                dependency_error=DependencyError('queue_1.sqlite', 'private-path', 'PRIVATE_PROMPT'),
                command_availability=(), readiness=SimpleNamespace(ready=False),
            )
            available = SimpleNamespace(
                desktop=DesktopSample(DesktopFreshness.FRESH, checked_at=121, observed_at=121),
                dependency_error=None, readiness=SimpleNamespace(ready=True),
                command_availability=(
                    CommandAvailability(PanelCapability.OPEN_CHAT, 'chat'),
                    CommandAvailability(PanelCapability.SET_MODE, 'chat'),
                    CommandAvailability(PanelCapability.PIN_CHAT, 'chat'),
                    CommandAvailability(PanelCapability.LAUNCH_ACTION, 'chat', UnavailableReason.QUEUE_PAUSED),
                ),
            )
            before = database.read_bytes()
            with patch('panel.bootstrap.diagnostics.observe_panel', return_value=unavailable) as observe:
                offline = inspect_panel(database, settings=settings)
                self.assertEqual(offline['ui']['status'], 'unavailable')
                self.assertEqual(offline['desktop_data']['freshness'], DesktopFreshness.UNOBSERVED)
                self.assertEqual(offline['command_block'], UnavailableReason.DESKTOP_DATA_UNAVAILABLE)
                with (directory / 'server.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    stale = inspect_panel(database, settings=settings)
                    self.assertEqual(stale['desktop_data']['freshness'], DesktopFreshness.STALE)
                    self.assertEqual(stale['desktop_data']['age_seconds'], 15)
                    self.assertEqual(stale['desktop_data']['unavailable_database'], 'queue_1.sqlite')
                    self.assertEqual(stale['command_block'], UnavailableReason.STALE_DESKTOP_DATA)
                    self.assertEqual(stale['ui']['owner']['request_id'], 'request')
                    self.assertEqual(stale['ui']['waiting'], 1)
                    observe.return_value = available
                    fresh = inspect_panel(database, settings=settings)
                    self.assertEqual(fresh['desktop_data']['freshness'], DesktopFreshness.FRESH)
                    self.assertIsNone(fresh['command_block'])
                    self.assertEqual({entry['command']: entry['reason'] for entry in fresh['blocked_commands']},
                                     {'open_chat': 'desktop_ui_busy', 'set_mode': 'desktop_ui_busy',
                                      'launch_action': 'queue_paused'})
            self.assertNotIn('PRIVATE_PROMPT', json.dumps([offline, stale, fresh]))
            self.assertNotIn('private-path', json.dumps(stale))
            self.assertEqual(before, database.read_bytes())
