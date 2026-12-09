"""Resolve a deployment root independently of process cwd and package depth."""
import os
from pathlib import Path


def project_root():
    explicit = os.environ.get('PANEL_PROJECT_ROOT')
    if explicit:
        return Path(explicit).expanduser().resolve()
    for candidate in Path(__file__).resolve().parents:
        if (candidate / 'mise.toml').is_file() and (candidate / 'frontend/package.json').is_file():
            return candidate
    raise RuntimeError('Set PANEL_PROJECT_ROOT to the Codex Panel project directory')
