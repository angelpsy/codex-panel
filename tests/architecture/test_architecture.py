"""Executable dependency rules for the application core."""
from pathlib import Path
import unittest
from architecture.rules import CORE, cycles, violations

PROJECT = Path(__file__).resolve().parents[2]
ROOT = PROJECT / 'backend/src'


class ArchitectureTests(unittest.TestCase):
    def sources(self):
        result = {}
        for path in ROOT.rglob('*.py'):
            parts = path.relative_to(ROOT).with_suffix('').parts
            result['.'.join(parts[:-1] if path.name == '__init__.py' else parts)] = path.read_text()
        return result

    def test_modules_use_public_boundaries_and_runtime_has_no_composition(self):
        self.assertEqual(violations(self.sources()), [])

    def test_core_has_no_dependency_cycles(self):
        core = {name: source for name, source in self.sources().items()
                if name.startswith(CORE)}
        self.assertEqual(cycles(core), [])

    def test_boundaries_reject_injected_forbidden_imports(self):
        cases = [
            ('panel.modules.chats.application', 'from panel.modules.execution.application.cancel import execute'),
            ('panel.modules.chats.application', 'from ..execution.application import cancel'),
            ('panel.modules.chats.application', 'from panel.modules.execution.domain.state import WAITING'),
            ('panel.modules.actions.actions', 'from panel.modules.actions.application import ActionCatalog'),
            ('panel.modules.execution.application.submit', 'from panel.modules.access.application import AccessService'),
            ('panel.adapters.inbound.http', 'from panel.modules.chats.application import pin'),
            ('panel.runtime.services', 'from panel.adapters.outbound.sqlite_store import SQLiteStore'),
            ('panel.runtime', 'from panel.adapters.outbound import sqlite_store'),
            ('panel.runtime.services', "__import__('panel.adapters.outbound.sqlite_store')"),
            ('panel.adapters.outbound.queue', 'from panel.bootstrap.container import build_runtime'),
            ('panel.presentation.read_model', 'from panel.modules.execution.application.execution import ExecutionCommands'),
        ]
        for module, addition in cases:
            with self.subTest(module=module, addition=addition):
                sources = self.sources()
                sources[module] += '\n' + addition + '\n'
                self.assertTrue(violations(sources))

    def test_cycle_check_rejects_injected_cycle(self):
        self.assertTrue(cycles({'application.a': 'from .b import B',
                                'application.b': 'from .a import A'}))

    def test_frontend_inner_layers_do_not_depend_on_view_or_http(self):
        frontend = PROJECT / 'frontend/src'
        for layer in ('application', 'domain'):
            for path in (frontend / layer).glob('*.mjs'):
                source = path.read_text()
                for dependency in ('document.', 'fetch(', '/api/', '../view/', '../adapters/', 'status === 401'):
                    with self.subTest(module=path.name, dependency=dependency):
                        self.assertNotIn(dependency, source)
        view = (frontend / 'view/panel.mjs').read_text()
        for dependency in ('setInterval(', 'fetch(', '/api/', 'adapters/http.mjs'):
            self.assertNotIn(dependency, view)
