"""Read the existing request journals for the panel projection."""
import json

from panel.adapters.outbound.request_state import delivery_path, read


class RunRecords:
    def __init__(self, data):
        self.data = data

    def keys(self):
        paths = sorted(self.data.glob('*/request.json'),
                       key=lambda path: path.stat().st_mtime, reverse=True)
        return [path.parent.name for path in paths]

    def request_path(self, key):
        return self.data / key / 'request.json'

    def request(self, key):
        return read(self.request_path(key))

    def delivery(self, key):
        path = delivery_path(self.request_path(key))
        return read(path) if path.exists() else None

    def cancellation(self, key):
        path = self.request_path(key).with_name('cancel.json')
        return read(path) if path.exists() else None

    def paused(self, thread):
        return (self.data / f'thread-{thread}-paused.json').exists()


class CapturedRuns:
    """A detached view of one SQLite read transaction."""
    def __init__(self, rows, pins, paused, revision, *, active=(), cancelling=()):
        self.rows = {row[0]: row[1:] for row in rows}
        self.pins, self.paused_threads, self.revision = tuple(pins), frozenset(paused), revision
        self.active_threads = frozenset(active)
        self.cancelling_threads = frozenset(cancelling)

    def keys(self):
        return self.rows.keys()

    def request(self, key):
        return self._record(key, 0)

    def delivery(self, key):
        return self._record(key, 1)

    journal = delivery

    def cancellation(self, key):
        return self._record(key, 2)

    operation = cancellation

    def paused(self, thread):
        return thread in self.paused_threads

    def _record(self, key, index):
        value = self.rows[key][index]
        return json.loads(value) if value is not None else None
