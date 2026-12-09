import importlib.util
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

path=Path(__file__).resolve().parents[2]/'scripts/diagnose-cancel-ui.py'
spec=importlib.util.spec_from_file_location('diagnostic',path)
diagnostic=importlib.util.module_from_spec(spec)
spec.loader.exec_module(diagnostic)


class DiagnosticTests(unittest.TestCase):
    def test_inspection_does_not_read_or_require_previous_test_log(self):
        thread = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(diagnostic,'ROOT',Path(tmp)), \
             patch.object(diagnostic.batch,'navigation',return_value=nullcontext()), \
             patch.object(diagnostic,'test_chat_id',return_value=thread) as configured, \
             patch.object(diagnostic,'DesktopClient') as desktop, \
             patch.object(Path,'read_text',side_effect=AssertionError('Must not read old test log')), \
             patch('builtins.print'):
            cycle = desktop.return_value
            cycle.thread_id = thread
            cycle.preset.return_value = {'observation': {'windows': []}}
            diagnostic.main()
            configured.assert_called_once_with(Path(tmp))
            cycle.open_chat.assert_called_once()
            preset = cycle.preset
            preset.assert_called_once()
            self.assertTrue(preset.call_args.args[1]['inspectOnly'])
            self.assertEqual(preset.call_args.args[1]['threadId'],thread)
            self.assertTrue((Path(tmp)/'.local/cancel-ui-diagnostic.json').exists())
