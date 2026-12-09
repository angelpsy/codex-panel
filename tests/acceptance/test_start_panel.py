import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch
from types import SimpleNamespace
spec=importlib.util.spec_from_file_location('start_panel',Path(__file__).resolve().parents[2]/'scripts/start-panel.py')
start=importlib.util.module_from_spec(spec);spec.loader.exec_module(start)

class StartupTests(unittest.TestCase):
    def setUp(self):
        self.prepare=patch.object(start,'prepare').start()
        self.addCleanup(patch.stopall)

    def test_tls_failure_does_not_launch_apps_or_http(self):
        self.prepare.side_effect=RuntimeError('certificate failed')
        with patch.object(start.subprocess,'run') as run,patch.object(start.os,'execve') as execute:
            with self.assertRaises(RuntimeError):start.main()
            run.assert_not_called();execute.assert_not_called()

    def test_start_opens_dependencies_once_and_executes_server(self):
        with patch.object(start.sys,'platform','darwin'),patch.dict(start.os.environ,{'PANEL_OPEN_APPS':'1'}), \
             patch.object(start.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run, \
             patch.object(start.os,'execve') as execute:
            start.main()
        self.assertEqual([call.args[0][-1] for call in run.call_args_list],['com.openai.codex','org.hammerspoon.Hammerspoon'])
        self.assertTrue(execute.call_args.args[1][-1].endswith('/src/server.py'))

    def test_no_app_launch_when_disabled(self):
        with patch.dict(start.os.environ,{'PANEL_OPEN_APPS':'0'}),patch.object(start.subprocess,'run') as run,patch.object(start.os,'execve'):
            start.main();run.assert_not_called()

    def test_sqlite_option_reaches_server_entrypoint(self):
        with patch.dict(start.os.environ, {'PANEL_OPEN_APPS': '0'}), patch.object(start.os, 'execve') as execute:
            start.main(['--sqlite', '/tmp/panel fixture.sqlite'])
        self.assertEqual(execute.call_args.args[1][-2:], ['--sqlite', '/tmp/panel fixture.sqlite'])
