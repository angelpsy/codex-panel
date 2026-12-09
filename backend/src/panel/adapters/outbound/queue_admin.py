"""File leases and records for queue management."""
from contextlib import contextmanager
import fcntl

from panel.adapters.outbound.recovery_files import available


class QueueLeases:
    def __init__(self, data):
        self.data = data

    def lock_path(self, thread):
        return self.data / f'thread-{thread}.lock'

    def available(self, thread):
        return available(self.lock_path(thread))

    @contextmanager
    def exclusive(self, thread):
        with self.lock_path(thread).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
