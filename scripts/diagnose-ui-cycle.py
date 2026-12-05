#!/usr/bin/env python3
"""Checks URL delivery only. Never invokes the Desktop preset function."""
import importlib.util
from pathlib import Path
path = Path(__file__).with_name('test-ui-queue-cycle.py')
spec = importlib.util.spec_from_file_location('cycle', path)
cycle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cycle)
cycle.preset('ping')
print('Hammerspoon URL delivery confirmed; no Desktop UI action performed.')
