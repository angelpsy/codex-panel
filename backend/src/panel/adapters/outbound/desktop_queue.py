"""Acquire the shared UI lease for diagnostics."""
import fcntl
from contextlib import contextmanager

@contextmanager
def navigation(root):
    with (root/'.local/ui-cycle.lock').open('a') as cycle_lock, (root/'.local/ui-navigation.lock').open('a') as nav_lock:
        fcntl.flock(cycle_lock, fcntl.LOCK_EX)
        fcntl.flock(nav_lock, fcntl.LOCK_EX)
        yield
