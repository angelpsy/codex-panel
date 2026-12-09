"""Explicit bindings for host facilities used by command entry points."""
from dataclasses import dataclass
from typing import Callable

@dataclass
class Controls:
    valid_mode: Callable
    change_mode: Callable
    open: Callable

@dataclass
class Scheduling:
    reap: Callable
    schedule: Callable
    active: Callable
