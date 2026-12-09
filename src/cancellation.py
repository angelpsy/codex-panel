"""Compatible cancellation entry point for existing scripts and Hammerspoon."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))


def Service(root, data, home, database=None, *, enqueue=None, navigation=None):
    from panel.bootstrap.local_services import build_cancellation
    return build_cancellation(root, data, home, database, enqueue=enqueue, navigation=navigation)


if __name__ == '__main__':
    from panel.bootstrap.local_cli import cancellation
    sys.exit(cancellation(sys.argv[1:]))
