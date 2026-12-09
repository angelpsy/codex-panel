"""Nonblocking file locks shared with host diagnostics."""
from contextlib import contextmanager
import fcntl
@contextmanager
def available(path):
    with path.open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
