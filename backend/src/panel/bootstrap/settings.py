"""Resolve host paths at the composition boundary."""
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Optional

from panel.adapters.outbound.desktop import codex_home

from panel.project_paths import project_root

ROOT = project_root()
DEFAULT_CLI = '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'


@dataclass(frozen=True)
class Settings:
    root: Path
    data: Path
    codex_home: Path
    cli: str
    database: Optional[Path] = None
    development: bool = False

    @classmethod
    def local(cls):
        return cls(ROOT, ROOT / '.local/panel', codex_home(), DEFAULT_CLI)

    def frontend_assets(self):
        override = os.environ.get('PANEL_ASSET_DIR')
        return Path(override).expanduser().resolve() if override else self.root / 'frontend/src'

    def require_database(self):
        database = self.selected_database()
        if database is None:
            raise SystemExit('SQLite database is not selected. Import the legacy journals and configure .local/panel-storage.')
        return database

    def selected_database(self):
        """Read the persisted backend choice. A broken choice must fail closed."""
        try:
            value = (self.root / '.local/panel-storage').read_text().strip()
        except FileNotFoundError:
            return None
        if not value:
            raise SystemExit('Empty SQLite selection in .local/panel-storage')
        return (self.root / value).resolve()
