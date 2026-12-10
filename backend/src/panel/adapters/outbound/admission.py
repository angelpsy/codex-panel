"""Local action and prompt catalog."""
import hashlib
import json

from panel.adapters.outbound.legacy_records import LegacyActionBinding
from panel.modules.actions.application import ActionSnapshot, ResolvedAction
from panel.modules.shared.errors import InvalidRequest
from panel.modules.shared.profile import ExecutionProfile

class FileCatalog:
    def __init__(self, root, *, development=False):
        self.config = root / 'config'
        self.development = development
        self.settings = self.config / 'dev' if development else self.config

    def _config_paths(self):
        return self.settings / 'execution.json', self.config / 'actions.json'

    @staticmethod
    def _signature(path):
        stat = path.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size

    def actions(self):
        execution_path, definitions_path = self._config_paths()
        execution = json.loads(execution_path.read_text())
        definitions = json.loads(definitions_path.read_text())
        if any(not isinstance(execution[key], str) or not execution[key].strip()
               for key in ('model', 'effort')):
            raise ValueError('Недопустимый профиль действия')
        ids = [action['id'] for action in definitions]
        if any(not isinstance(key, str) or not key.strip() for key in ids) or len(ids) != len(set(ids)):
            raise ValueError('Недопустимые или повторяющиеся ID действий')
        if self.development:
            definitions = [dict(action, label='Тест · ' + action['label'], prompt='test-' + action['prompt'])
                           for action in definitions]
        return [dict(action, model=execution['model'], effort=execution['effort'], execution=execution)
                for action in definitions]

    def _prompt_path(self, action):
        directory = (self.settings / 'prompts').resolve()
        path = (directory / action['prompt']).resolve()
        if path.parent != directory:
            raise ValueError('Недопустимый путь промпта')
        return path

    def resolve(self, action_id):
        paths = self._config_paths()
        for _ in range(3):
            signatures = tuple(map(self._signature, paths))
            definition = next((item for item in self.actions() if item['id'] == action_id), None)
            if definition is None:
                if signatures == tuple(map(self._signature, paths)):
                    raise InvalidRequest('Неизвестное действие')
                continue
            path = self._prompt_path(definition)
            prompt_revision = self._signature(path)
            prompt = path.read_text()
            if (tuple(map(self._signature, paths)) != signatures or path != self._prompt_path(definition)
                    or self._signature(path) != prompt_revision):
                continue
            digest = hashlib.sha256(json.dumps([definition, prompt], sort_keys=True).encode()).hexdigest()
            profile = ExecutionProfile(definition['model'], definition['effort'])
            return ResolvedAction(ActionSnapshot(action_id, prompt, profile, digest), LegacyActionBinding(definition))
        raise ValueError('Настройки действий изменились. Повторите попытку.')
