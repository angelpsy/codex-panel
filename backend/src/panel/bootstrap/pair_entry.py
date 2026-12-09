"""Compatibility pairing CLI and trusted local operations."""
import sys
from pathlib import Path

from panel.bootstrap.settings import Settings


def main():
    from panel.bootstrap.local_cli import pair

    args = sys.argv[1:]
    if args and (len(args) != 2 or args[0] != '--sqlite'):
        raise SystemExit('Usage: pairing.py [--sqlite PATH]')
    settings = Settings.local()
    pair(Path(args[1]).resolve() if args else settings.require_database())
