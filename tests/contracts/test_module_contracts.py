"""Public module interfaces are usable without neighboring implementations."""
from contextlib import nullcontext
from types import SimpleNamespace
import subprocess
import sys
import unittest

from panel.modules.chats.application import ChatCommands, ChatQueries, ChatMetadata, ChatView


class ModuleContractTests(unittest.TestCase):
    def test_chats_owns_pins_and_navigation_without_execution_store(self):
        ids, navigation = [], []
        directory = SimpleNamespace(metadata=lambda thread: ChatMetadata(thread, 'Chat'),
                                    active=lambda thread: False, queued=lambda thread: False,
                                    recent_ids=lambda selection: selection.pinned_first or ['recent'])
        pins = SimpleNamespace(pinned=lambda: list(ids), existing=set,
                               save_pins=lambda value: ids.__setitem__(slice(None), value))
        queries = ChatQueries(directory, pins.pinned, lambda thread: False)
        commands = ChatCommands(queries, pins, navigation.append, nullcontext())
        commands.pin('old', True)
        commands.pin('old', True)
        self.assertEqual(ids, ['old'])
        self.assertEqual(queries.recent(), [ChatView(ChatMetadata('old', 'Chat'), pinned=True)])
        commands.open('old')
        self.assertEqual(navigation, ['old'])
        commands.pin('old', False)
        self.assertEqual(ids, [])

    def test_action_resolution_retries_if_config_changes_during_read(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from panel.adapters.outbound.admission import FileCatalog

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'config'
            (config / 'prompts').mkdir(parents=True)
            (config / 'actions.json').write_text(json.dumps([{'id': 'review', 'prompt': 'review.md'}]))
            (config / 'prompts/review.md').write_text('review prompt')
            profile = config / 'execution.json'
            profile.write_text(json.dumps({'model': 'astra', 'effort': 'high'}))
            catalog = FileCatalog(root)
            original = catalog.actions

            def change_once():
                definitions = original()
                profile.write_text(json.dumps({'model': 'sol', 'effort': 'medium'}))
                return definitions

            with patch.object(catalog, 'actions') as actions:
                def load():
                    actions.side_effect = original
                    return change_once()
                actions.side_effect = load
                result = catalog.resolve('review')
            self.assertEqual(result.snapshot.profile.settings, ('sol', 'medium'))
            self.assertEqual(result.snapshot.prompt, 'review prompt')
            self.assertEqual(result.snapshot.content_digest, catalog.resolve('review').snapshot.content_digest)

    def test_dev_catalog_keeps_all_sleep_prompts_separate_from_normal_reviews(self):
        import json

        from panel.adapters.outbound.admission import FileCatalog
        from panel.bootstrap.settings import Settings

        root = Settings.local().root
        production = FileCatalog(root)
        development = FileCatalog(root, development=True)
        profiles = [json.loads((root / path).read_text())
                    for path in ('config/execution.json', 'config/dev/execution.json')]
        checks = (
            ('review-behavior', '$behavior-review', 10000),
            ('review-quality', '$quality-review', 20000),
            ('review-figma', 'фреймы Figma', 30000),
        )
        for action, instruction, delay in checks:
            with self.subTest(action=action):
                normal = production.resolve(action)
                test = development.resolve(action)
                self.assertIn(instruction, normal.snapshot.prompt)
                self.assertIn(f'duration_ms={delay}', test.snapshot.prompt)
                self.assertNotIn('clock.sleep', normal.snapshot.prompt)
                for result, profile in zip((normal, test), profiles):
                    self.assertEqual(result.snapshot.profile.settings, (profile['model'], profile['effort']))
                self.assertEqual(test.binding.fields['prompt'], f'test-{action}.md')
                self.assertTrue(test.binding.fields['label'].startswith('Тест · '))
                self.assertEqual(normal.snapshot.action_id, test.snapshot.action_id)

    def test_public_modules_import_without_host_infrastructure(self):
        script = '''
import sys
from panel.modules.execution.application import execution
from panel.modules.chats import application as chats
from panel.modules.actions import application as actions
from panel.modules.access import application as access
for name in sys.modules:
    assert not name.startswith(('panel.adapters.', 'panel.bootstrap.', 'panel.runtime.')), name
assert not {'desktop', 'codex_data', 'sqlite3', 'subprocess'} & sys.modules.keys()
'''
        result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
