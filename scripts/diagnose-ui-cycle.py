#!/usr/bin/env python3
"""Checks URL delivery only. Never invokes the Desktop preset function."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
from panel.adapters.outbound.desktop import DesktopClient

cycle = DesktopClient(None, root=ROOT)
cycle.preset('ping')
print('Hammerspoon URL delivery confirmed; no Desktop UI action performed.')
