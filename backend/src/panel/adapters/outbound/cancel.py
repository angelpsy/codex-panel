"""Hammerspoon cancellation execution adapter; guard arguments stay outside core."""
import time
import uuid
from panel.modules.execution.application.storage import StopPause
from panel.adapters.outbound.legacy_records import LegacyCancellationCodec
from panel.adapters.outbound.request_state import delivery_path, read

class CancellationFiles:
    """Read-only access to legacy guard journals."""
    def __init__(self, data):
        self.data = data

    def paths(self, rid):
        directory = self.data / str(uuid.UUID(rid))
        request = directory / 'request.json'
        return request, delivery_path(request), directory / 'cancel.json'

    def request(self, rid):
        return read(self.paths(rid)[0])

    def thread(self, rid):
        return self.request(rid)['threadId']

    def operation(self, rid):
        path = self.paths(rid)[2]
        return read(path) if path.exists() else None

    def load_operation(self, rid):
        operation = self.operation(rid)
        return LegacyCancellationCodec.decode(operation) if operation is not None else None

    def journal(self, rid):
        path = self.paths(rid)[1]
        return read(path) if path.exists() else None

class CancelExecution:
    def __init__(self, records, rid, cycle, locate, query, guard_paths):
        self.records, self.rid, self.cycle = records, rid, cycle
        self.observe, self.query, self.guard_paths = locate, query, guard_paths
        self.guard_backend = []
        self.tid = records.request(rid)['threadId']
    def locate(self): return self.observe(self.rid)
    def open_chat(self): return self.cycle.open_chat()
    def title(self):
        rows = self.query('state_5.sqlite',
            "select coalesce(nullif(trim(name),''),'Без названия') from threads where id=?", (self.tid,))
        if not rows: raise ValueError('Чат не найден')
        return rows[0][0]
    def prepare(self, operation, requires_pause):
        pause = None
        if requires_pause:
            pause = StopPause(self.tid, self.rid, time.time())
        self.records.prepare(operation, pause)

    def save(self, operation):
        self.records.finish(operation)

    def press(self, op):
        journal = self.records.journal(self.rid)
        values = dict(threadId=self.tid, requestId=self.rid, operationId=op.operation_id,
            marker=journal.get('cancelMarker', '[Codex Panel request: ' + self.rid + ']'),
            title=op.ui_title, allowTitleGuard=op.kind=='stop', expiresAt=op.expires_at,
            guardArgs=[*self.guard_paths, self.rid, op.operation_id, *self.guard_backend])
        self.cycle.preset('delete_queue' if op.kind=='delete' else 'stop_turn', values)
