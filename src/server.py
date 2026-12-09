"""Compatibility entry point used by mise and existing queue workers."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))

from panel.bootstrap.main import main

if __name__ == '__main__':
    main(sys.argv[1:])
