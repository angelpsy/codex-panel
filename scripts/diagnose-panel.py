#!/usr/bin/env python3
"""Local read-only diagnostics launcher."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend/src'))

from panel.bootstrap.diagnostics import main

if __name__ == '__main__':
    main()
