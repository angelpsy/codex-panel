"""Compatibility entry point for mise run pair."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))

from panel.bootstrap.pair_entry import main

if __name__ == '__main__':
    main()
