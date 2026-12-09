#!/usr/bin/env python3
"""Copy and verify legacy panel state in a separate SQLite database."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))
from panel.adapters.outbound.sqlite_migration import import_snapshot, snapshot_legacy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path, help='Private directory for the snapshot and database')
    parser.add_argument('--source', type=Path, help='Create a new snapshot from this legacy directory')
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    try:
        if args.source:
            source = args.source.resolve()
            if workspace == source or source in workspace.parents:
                raise ValueError('Rehearsal must be outside the active data directory')
            workspace.mkdir(mode=0o700)
            snapshot_legacy(source, workspace / 'snapshot')
        result = import_snapshot(workspace / 'snapshot', workspace / 'panel.sqlite')
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f'Rehearsal failed: {error}\n')
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 1 if result['quarantined'] else 0


if __name__ == '__main__':
    sys.exit(main())
