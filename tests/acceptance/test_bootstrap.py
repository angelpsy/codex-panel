from dataclasses import replace
import io
import fcntl
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fixtures.panel_runtime import sqlite_settings
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.modules.access.application import CommandContext, Principal
from panel.bootstrap.container import build_application
from panel.bootstrap.settings import ROOT, Settings


class BootstrapTests(unittest.TestCase):
    def test_checkout_entrypoints_resolve_project_and_built_assets_from_another_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            destination = workspace / 'web'
            subprocess.run(['node', str(ROOT / 'frontend/build.mjs'), str(destination)],
                           cwd=workspace, check=True, timeout=10)
            settings = sqlite_settings(workspace / '.local/test', root=workspace)
            with SQLiteStore(settings.database).transaction() as tx:
                tx.save_metadata('import', {'quarantined': {}})
            (workspace / '.local/panel-storage').write_text(str(settings.database))
            env = {**os.environ, 'PANEL_PROJECT_ROOT': str(workspace),
                   'PANEL_ASSET_DIR': str(destination)}
            env.pop('PYTHONPATH', None)
            result = subprocess.run([sys.executable, '-B', str(ROOT / 'src/pairing.py')],
                                    cwd=workspace, env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stdout, r'Код сопряжения: \d{8}')
            self.assertFalse((workspace / '.local/panel/pairing.json').exists())
            with patch.dict(os.environ, {'PANEL_ASSET_DIR': str(destination)}):
                app = build_application(settings)
            for path in ('/', '/bootstrap.mjs', '/panel.mjs', '/state.mjs', '/transport.mjs'):
                handler = object.__new__(app.handler)
                handler.path = path
                handler.reply = Mock()
                handler.do_GET()
                status, body, mime = handler.reply.call_args.args
                self.assertEqual(status, 200, path)
                self.assertTrue(body)
                self.assertIn('text/', mime)

    def test_local_services_do_not_start_runtime_or_http(self):
        from panel.bootstrap.local_cli import cancellation

        with tempfile.TemporaryDirectory() as directory, \
             patch('panel.bootstrap.container.build_components', side_effect=AssertionError('full runtime')), \
             patch('sys.stdout', new_callable=io.StringIO) as output:
            data = Path(directory)
            request = '11111111-1111-4111-8111-111111111111'
            folder = data / request
            folder.mkdir()
            (folder / 'cancel.json').write_text(json.dumps({'operationId': 'old', 'status': 'working', 'expiresAt': 0}))
            self.assertEqual(cancellation(['--guard', str(ROOT), str(data), str(data), request, 'old']), 1)
            self.assertIn('Команда отмены устарела', output.getvalue())

    def test_sqlite_pair_uses_the_same_session_service_as_http(self):
        from panel.adapters.outbound.sqlite_store import SQLiteStore
        from panel.bootstrap.local_cli import pair

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            database = data / 'panel.sqlite'
            store = SQLiteStore(database)
            store.initialize()
            with store.transaction() as tx:
                tx.save_metadata('import', {'quarantined': {}})
            app = build_application(replace(Settings.local(), data=data, database=database))
            self.addCleanup(app.runtime.join)
            self.addCleanup(app.runtime.stop_admitting)
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                pair(database)
            code = output.getvalue().splitlines()[0].split(': ')[1]
            token = app.access.pair(code)
            self.assertEqual(app.access.identify(session_token=token).principal, Principal.PAIRED_BROWSER)
            self.assertIsNone(app.access.pair(code))

    def test_persisted_sqlite_choice_resolves_relative_to_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.local').mkdir()
            settings = replace(Settings.local(), root=root)
            self.assertIsNone(settings.selected_database())
            marker = root / '.local/panel-storage'
            marker.write_text('.local/sqlite-active/panel.sqlite\n')
            self.assertEqual(settings.selected_database(), (root / '.local/sqlite-active/panel.sqlite').resolve())
            marker.write_text('\n')
            with self.assertRaises(SystemExit):
                settings.selected_database()

    def test_sqlite_startup_refuses_live_json_server_or_worker(self):
        from panel.bootstrap.main import startup_leases

        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / 'json'
            sqlite = Path(directory) / 'sqlite'
            legacy.mkdir()
            sqlite.mkdir()
            for name in ('server.lock', 'thread-test.lock', 'cancel-test.lock'):
                with self.subTest(lock=name), (legacy / name).open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with self.assertRaisesRegex(SystemExit, 'общую блокировку|Обработчик JSON'):
                        with startup_leases(sqlite, legacy):
                            self.fail('SQLite obtained leases while JSON is active')
            with startup_leases(sqlite, legacy):
                with self.assertRaisesRegex(SystemExit, r'\(SQLite\) уже запущена'):
                    with startup_leases(sqlite, legacy):
                        self.fail('A second SQLite process obtained the active runtime lease')
                with (legacy / 'server.lock').open('a') as lock, self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_builds_do_not_share_http_data_or_runtime_state(self):
        request_id = '11111111-1111-4111-8111-111111111111'
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            first = build_application(sqlite_settings(base / 'first'))
            second = build_application(sqlite_settings(base / 'second'))
            for app, prompt in [(first, 'Fixture A'), (second, 'Fixture B')]:
                with SQLiteStore(app.settings.database).transaction() as tx:
                    tx.import_request({'requestId': request_id, 'threadId': 'chat',
                                       'status': 'completed', 'actionId': 'review', 'prompt': prompt}, None, None)
                request = object.__new__(app.handler)
                request.path = '/api/request/' + request_id
                request.context = lambda: CommandContext(Principal.LOCAL_OPERATOR)
                request.reply = Mock()
                request.do_GET()
                request.reply.assert_called_once_with(200, {'prompt': prompt})

            first.queries.cache.last_good = {'chats': []}
            first.runtime.recovery_stop.set()
            self.assertIsNone(second.queries.cache.last_good)
            self.assertFalse(second.runtime.recovery_stop.is_set())
            self.assertIsNot(first.runtime.admission_lock, second.runtime.admission_lock)

    def test_retired_sqlite_worker_cannot_bypass_runtime(self):
        from panel.bootstrap.main import main
        from panel.runtime.services import PanelRuntime

        args = ['--worker', 'request.json', 'root', 'data', 'home', 'codex', 'panel.sqlite']
        with patch.object(PanelRuntime, 'worker') as worker:
            for command in (args, [*args, '--steps']):
                with self.assertRaisesRegex(SystemExit, 'SQLite uses the panel runtime'):
                    main(command)
        worker.assert_not_called()

    def test_retired_sqlite_cancellation_runner_cannot_bypass_ui_arbiter(self):
        from panel.bootstrap.local_cli import cancellation

        with patch('panel.adapters.outbound.cancellation_service.CancellationService.run') as run, patch('sys.stdout', new_callable=io.StringIO):
            result = cancellation(['--run', 'root', 'data', 'home', 'request', '--sqlite', 'panel.sqlite'])
        self.assertEqual(result, 1)
        run.assert_not_called()

    def test_main_serves_with_verified_sqlite_selection(self):
        from panel.bootstrap.main import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / '.local/panel'
            fixture = sqlite_settings(root / 'sqlite', root=root)
            (root / '.local').mkdir()
            (root / '.local/panel-storage').write_text(str(fixture.database))
            with SQLiteStore(fixture.database).transaction() as tx:
                tx.save_metadata('import', {'quarantined': {}})
            settings = replace(fixture, data=legacy, codex_home=root / 'absent-codex')
            with patch.object(Settings, 'local', return_value=settings), \
                 patch('panel.bootstrap.main.ThreadingHTTPServer') as http, \
                 patch('panel.bootstrap.main.startup_links', return_value=[]), \
                 patch('sys.stdout', new_callable=io.StringIO):
                main([])
            http.return_value.serve_forever.assert_called_once()
            http.return_value.server_close.assert_called_once()
            self.assertTrue((fixture.database.parent / 'fixture.sqlite.runtime/server.lock').exists())
            self.assertEqual(list(legacy.glob('**/*.json')), [])

    def test_runtime_ignores_archived_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            historical = data / 'old' / 'request.json'
            historical.parent.mkdir()
            original = json.dumps({'requestId': 'old', 'threadId': 'chat',
                                   'actionId': 'review', 'status': 'waiting_for_chat'})
            historical.write_text(original)
            app = build_application(sqlite_settings(data))
            with patch.object(app.desktop_data, 'check'), patch.object(app.runtime, 'readiness', return_value=True), \
                 patch.object(app.runtime, 'schedule') as schedule:
                app.runtime.recovery_tick()
                schedule.assert_not_called()
            self.assertEqual(app.runtime.work.recovery_candidates(), [])
            self.assertEqual(historical.read_text(), original)

    def test_entrypoints_fail_closed_without_sqlite_selection(self):
        from panel.bootstrap.main import main

        with tempfile.TemporaryDirectory() as directory:
            settings = replace(Settings.local(), root=Path(directory), data=Path(directory))
            with patch.object(Settings, 'local', return_value=settings), patch.object(sys, 'argv', ['pairing.py']):
                with self.assertRaisesRegex(SystemExit, 'SQLite database is not selected'):
                    runpy.run_path(str(ROOT / 'src/pairing.py'), run_name='__main__')
                with self.assertRaisesRegex(SystemExit, 'SQLite database is not selected'):
                    main([])
            with self.assertRaisesRegex(ValueError, 'SQLite'):
                build_application(settings)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_legacy_guard_preserves_exit_status_and_message(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            request_id = '11111111-1111-4111-8111-111111111111'
            path = data / request_id / 'cancel.json'
            path.parent.mkdir()
            path.write_text(json.dumps({'operationId': 'old', 'status': 'working', 'expiresAt': 0}))
            result = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'src/cancellation.py'), '--guard',
                 str(ROOT), directory, directory, request_id, 'old'],
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout.strip(), 'Команда отмены устарела')
