"""SQLite storage owned by the panel. No access to Codex Desktop databases."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from weakref import WeakValueDictionary

from panel.adapters.outbound.session_records import SessionRecords
from panel.modules.execution.application.storage import StorageConflict
from panel.modules.execution.domain.execution import can_update_delivery
from panel.modules.execution.domain.state import ACTIVE_CANCEL, ATTENTION, WAITING, TERMINAL, terminal_status

# Keep the panel's short transactions serialized inside the threaded runtime.
# Separate processes such as the cancellation guard still use SQLite's own locks.
_connection_locks = WeakValueDictionary()
_registry_lock = threading.Lock()

EFFECT_GENERATION_PREFIX = 'effect-generation:'
EFFECT_INPUTS = frozenset({'paused', 'cancel', 'manual-mode', 'manual-intent'})

SCHEMA = """
CREATE TABLE requests (
    id TEXT PRIMARY KEY, thread TEXT NOT NULL, action TEXT NOT NULL,
    sequence INTEGER NOT NULL UNIQUE, revision INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX request_thread_order ON requests(thread, sequence);
CREATE TABLE delivery (
    request_id TEXT PRIMARY KEY REFERENCES requests(id), payload TEXT NOT NULL
);
CREATE TABLE cancellation (
    request_id TEXT PRIMARY KEY REFERENCES requests(id), payload TEXT NOT NULL
);
CREATE TABLE work (
    request_id TEXT PRIMARY KEY REFERENCES requests(id), kind TEXT NOT NULL
);
CREATE TABLE chat_state (
    thread TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(thread, kind)
);
CREATE TABLE metadata (key TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE retained_files (path TEXT PRIMARY KEY, content BLOB NOT NULL);
"""

SESSION_SCHEMA = """
CREATE TABLE execution_sessions (
    thread TEXT PRIMARY KEY, anchor TEXT NOT NULL REFERENCES requests(id),
    revision INTEGER NOT NULL, phase TEXT NOT NULL, not_before REAL NOT NULL, payload TEXT NOT NULL
)
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


class SQLiteStore:
    def __init__(self, path):
        self.path = Path(path)
        lock_key = self.path.resolve()
        with _registry_lock:
            self._connection_lock = _connection_locks.get(lock_key)
            if self._connection_lock is None:
                self._connection_lock = threading.RLock()
                _connection_locks[lock_key] = self._connection_lock

    def initialize(self):
        # Exclusive creation also keeps secrets out of a preexisting public file.
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.connection() as conn:
            conn.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + SESSION_SCHEMA
                               + ';\nPRAGMA user_version=2;\nCOMMIT;')

    def upgrade_sessions(self):
        with self.snapshot() as tx:
            if tx.conn.execute('PRAGMA user_version').fetchone()[0] == 2:
                return
        with self.transaction() as tx:
            version = tx.conn.execute('PRAGMA user_version').fetchone()[0]
            if version == 1:
                tx.conn.execute(SESSION_SCHEMA)
                tx.conn.execute('PRAGMA user_version=2')
            elif version != 2:
                raise StorageConflict('Unsupported panel database version')

    @contextmanager
    def connection(self, *, readonly=False):
        mode = 'ro' if readonly else 'rw'
        with self._connection_lock:
            conn = sqlite3.connect(self.path.resolve().as_uri() + '?mode=' + mode, uri=True, timeout=5)
            try:
                conn.execute('PRAGMA foreign_keys=ON')
                yield conn
            finally:
                conn.close()

    @contextmanager
    def transaction(self):
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            try:
                yield Transaction(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @contextmanager
    def snapshot(self):
        with self.connection(readonly=True) as conn:
            conn.execute('BEGIN')
            yield Transaction(conn)


class Transaction:
    def __init__(self, conn):
        self.conn = conn

    def _payload(self, sql, parameters):
        row = self.conn.execute(sql, parameters).fetchone()
        return json.loads(row[0]) if row else None

    def active_session(self, thread):
        return self._payload(
            "SELECT payload FROM execution_sessions WHERE thread=? AND phase NOT IN ('done','halted')", (thread,))

    def due_sessions(self, now):
        return self.conn.execute(
            "SELECT thread,anchor FROM execution_sessions WHERE phase NOT IN ('done','halted') "
            "AND not_before<=? ORDER BY not_before,thread", (now,)).fetchall()

    def save_session(self, thread, expected_revision, payload):
        current = self.conn.execute(
            'SELECT revision,phase FROM execution_sessions WHERE thread=?', (thread,)).fetchone()
        if expected_revision == -1:
            if current and current[1] not in ('done', 'halted'):
                raise StorageConflict('Execution session already exists')
        elif current is None or current[0] != expected_revision or current[1] in ('done', 'halted'):
            raise StorageConflict('Execution session revision changed')
        revision = current[0] + 1 if current else 0
        value = dict(payload, revision=revision)
        self.conn.execute('INSERT INTO execution_sessions VALUES (?,?,?,?,?,?) '
                          'ON CONFLICT(thread) DO UPDATE SET anchor=excluded.anchor,revision=excluded.revision,'
                          'phase=excluded.phase,not_before=excluded.not_before,payload=excluded.payload',
                          (thread, value['anchor'], revision, value['phase'], value['not_before'], encode(value)))
        return revision

    def request(self, key):
        return self._payload('SELECT payload FROM requests WHERE id=?', (key,))

    def diagnostic_summary(self):
        schema = self.conn.execute('PRAGMA user_version').fetchone()[0]
        sessions = []
        if schema >= 2:
            sessions = [dict(thread_id=thread, request_id=anchor, phase=phase,
                             revision=revision, next_check_at=not_before)
                        for thread, anchor, phase, revision, not_before in self.conn.execute(
                            "SELECT thread,anchor,phase,revision,not_before FROM execution_sessions "
                            "WHERE phase NOT IN ('done','halted') ORDER BY not_before,thread")]
        cancellations = []
        for raw, in self.conn.execute("SELECT payload FROM cancellation"):
            operation = json.loads(raw)
            if operation.get('status') not in ACTIVE_CANCEL:
                continue
            cancellations.append(dict(request_id=operation['requestId'], thread_id=operation['threadId'],
                                      operation_id=operation['operationId'], kind=operation['kind'],
                                      status=operation['status']))
        work = [dict(request_id=key, kind=kind) for key, kind in self.conn.execute(
            'SELECT request_id,kind FROM work ORDER BY request_id')]
        pauses = [thread for thread, in self.conn.execute(
            "SELECT thread FROM chat_state WHERE kind='paused' ORDER BY thread")]
        return dict(schema=schema, sessions=sessions, cancellations=cancellations,
                    work=work, paused_threads=pauses)

    def panel_rows(self):
        rows = self.conn.execute(
            "SELECT r.id, r.payload, d.payload, c.payload FROM requests r "
            "LEFT JOIN delivery d ON d.request_id=r.id "
            "LEFT JOIN cancellation c ON c.request_id=r.id "
            "LEFT JOIN metadata m ON m.key = 'modified:' || r.id "
            "ORDER BY CAST(m.payload AS REAL) DESC, r.sequence DESC"
        ).fetchall()
        paused = [row[0] for row in self.conn.execute(
            "SELECT thread FROM chat_state WHERE kind='paused' ORDER BY thread")]
        active = [row[0] for row in self.conn.execute(
            "SELECT thread FROM execution_sessions WHERE phase NOT IN ('done','halted') ORDER BY thread")]
        cancelling = [row[0] for row in self.conn.execute(
            "SELECT thread FROM chat_state WHERE kind='cancel' ORDER BY thread")]
        return rows, self.metadata('pins') or [], paused, active, cancelling

    def recent_keys(self):
        return [row[0] for row in self.conn.execute(
            "SELECT r.id FROM requests r LEFT JOIN metadata m ON m.key = 'modified:' || r.id "
            "ORDER BY CAST(m.payload AS REAL) DESC, r.sequence DESC")]

    def pending(self, thread=None, *, for_execution=False):
        sql = ('SELECT r.id,r.payload,d.payload,c.payload FROM requests r '
               'LEFT JOIN delivery d ON d.request_id=r.id '
               'LEFT JOIN cancellation c ON c.request_id=r.id')
        args = ()
        if thread is not None:
            sql += ' WHERE r.thread=?'
            args = (thread,)
        result = []
        for key, raw, journal, cancellation in self.conn.execute(sql + ' ORDER BY r.sequence', args):
            if cancellation is not None and json.loads(cancellation).get('status') == 'deleted':
                continue
            request = json.loads(raw)
            phase = json.loads(journal).get('phase') if journal is not None else None
            request['status'] = terminal_status(request['status'], phase)
            # Queue delivery always records its intent first. A failed row without
            # that intent stays visible in history but cannot block later work.
            if for_execution and journal is None and request['status'] == ATTENTION:
                continue
            if request['status'] not in TERMINAL:
                result.append((key, request))
        return result

    def is_unsent(self, key):
        request = self.request(key)
        return (request is not None and request['status'] == WAITING
                and self.delivery(key) is None and self.conn.execute(
                    'SELECT 1 FROM work WHERE request_id=?', (key,)).fetchone() is not None)

    def update_request(self, key, value):
        current = self.request(key)
        if current is None or any(current[field] != value[field] for field in ('requestId', 'threadId', 'actionId')):
            raise StorageConflict('Идентификатор запроса изменился')
        self.conn.execute('UPDATE requests SET revision=revision+1,payload=? WHERE id=?', (encode(value), key))
        self.save_metadata('modified:' + key, time.time())
        if value['status'] != WAITING:
            self.conn.execute('DELETE FROM work WHERE request_id=?', (key,))

    def remove_chat(self, thread, kind):
        removed = self.conn.execute('DELETE FROM chat_state WHERE thread=? AND kind=?', (thread, kind)).rowcount
        if removed and kind in EFFECT_INPUTS:
            self.bump_effect_generation(thread)

    def request_revision(self, key):
        row = self.conn.execute('SELECT revision FROM requests WHERE id=?', (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return row[0]

    def request_keys(self):
        return [row[0] for row in self.conn.execute('SELECT id FROM requests ORDER BY sequence')]

    def delivery(self, key):
        return self._payload('SELECT payload FROM delivery WHERE request_id=?', (key,))

    def cancellation(self, key):
        return self._payload('SELECT payload FROM cancellation WHERE request_id=?', (key,))

    def chat(self, thread, kind):
        return self._payload('SELECT payload FROM chat_state WHERE thread=? AND kind=?', (thread, kind))

    def metadata(self, key):
        return self._payload('SELECT payload FROM metadata WHERE key=?', (key,))

    def save_metadata(self, key, value):
        self.conn.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, encode(value)))

    def save_chat(self, thread, kind, value):
        self.conn.execute('INSERT OR REPLACE INTO chat_state VALUES (?,?,?)', (thread, kind, encode(value)))
        if kind in EFFECT_INPUTS:
            self.bump_effect_generation(thread)

    def effect_generation(self, thread):
        return self.metadata(EFFECT_GENERATION_PREFIX + thread) or 0

    def bump_effect_generation(self, thread):
        self.save_metadata(EFFECT_GENERATION_PREFIX + thread, self.effect_generation(thread) + 1)

    def _insert_request(self, request):
        self.conn.execute(
            'INSERT INTO requests(id,thread,action,sequence,payload) '
            'VALUES (?,?,?,(SELECT COALESCE(MAX(sequence),0)+1 FROM requests),?)',
            (request['requestId'], request['threadId'], request['actionId'], encode(request)),
        )

    def _enqueue(self, request_id):
        self.conn.execute('INSERT INTO work VALUES (?,?)', (request_id, 'advance'))

    def work_keys(self):
        return [row[0] for row in self.conn.execute(
            'SELECT w.request_id FROM work w JOIN requests r ON r.id=w.request_id ORDER BY r.sequence')]

    def admit(self, request):
        key, thread = request['requestId'], request['threadId']
        old = self.request(key)
        if old is not None:
            if (old['threadId'], old['actionId']) != (thread, request['actionId']):
                raise StorageConflict('requestId уже использован')
            return False
        if self.chat(thread, 'paused') is not None or request['status'] != WAITING:
            raise StorageConflict('Запрос не может быть поставлен в очередь')
        self._insert_request(request)
        self._enqueue(key)
        self.save_metadata('modified:' + key, time.time())
        return True

    def _check_revision(self, key, revision):
        if self.request_revision(key) != revision:
            raise StorageConflict('Ревизия запроса изменилась')

    def _write_delivery(self, key, request, journal):
        self.conn.execute('INSERT OR REPLACE INTO delivery VALUES (?,?)', (key, encode(journal)))
        summary = dict(request, status=journal['phase'], error=journal.get('error'))
        self.update_request(key, summary)

    def prepare_delivery(self, request_id, revision, journal):
        self._check_revision(request_id, revision)
        request = self.request(request_id)
        thread = request['threadId']
        if (not self.is_unsent(request_id)
                or journal.get('phase') != 'enqueueing'
                or journal.get('requestId') != request_id or journal.get('threadId') != thread
                or self.chat(thread, 'paused') is not None or self.chat(thread, 'cancel') is not None):
            raise StorageConflict('Доставка не может быть подготовлена')
        self._write_delivery(request_id, request, journal)
        # Prepared work must pass reconciliation before it can be advanced.
        self.conn.execute('DELETE FROM work WHERE request_id=?', (request_id,))

    def record_delivery(self, request_id, revision, journal, summary=None):
        self._check_revision(request_id, revision)
        old = self.delivery(request_id)
        phase = journal.get('phase')
        if old is None or phase in (None, WAITING, 'enqueueing'):
            raise StorageConflict('Нет незавершённого намерения доставки')
        if not can_update_delivery(old['phase'], phase):
            raise StorageConflict('Журнал доставки уже завершён')
        for field in ('requestId', 'threadId', 'prompt', 'afterOrdinal', 'queueId'):
            if field in old and old[field] != journal.get(field):
                raise StorageConflict('Изменились доказательства доставки')
        self._write_delivery(request_id, self.request(request_id) if summary is None else summary, journal)

    def save_cancel_confirmation(self, thread, progress):
        rid, operation_id = progress['request_id'], progress['operation_id']
        operation = self.cancellation(rid)
        if (operation is None or operation['status'] != 'working'
                or operation['operationId'] != operation_id or operation['threadId'] != thread
                or self.chat(thread, 'cancel') != {'requestId': rid, 'operationId': operation_id}):
            raise StorageConflict('Операция отмены изменилась')
        self.save_chat(thread, 'cancel-confirmation', progress)

    def due_cancel_confirmations(self, now):
        rows = self.conn.execute(
            "SELECT p.payload FROM chat_state p JOIN chat_state b "
            "ON p.thread=b.thread AND b.kind='cancel' WHERE p.kind='cancel-confirmation'"
        )
        return [p['request_id'] for row in rows
                if (p := json.loads(row[0]))['not_before'] <= now]

    def abandon_cancellation(self, key, thread, operation):
        current = self.cancellation(key)
        if current is None or current.get('operationId') != operation.get('operationId') or current['status'] not in ACTIVE_CANCEL:
            return
        self.conn.execute('UPDATE cancellation SET payload=? WHERE request_id=?', (encode(operation), key))
        if operation.get('kind') == 'stop':
            self.save_chat(thread, 'paused', dict(threadId=thread, reason=
                'Неподтверждённая остановка после перезапуска; Resume запрещён'))
        if (self.chat(thread, 'cancel') or {}).get('operationId') == operation['operationId']:
            self.remove_chat(thread, 'cancel')
            self.remove_chat(thread, 'cancel-confirmation')

    def begin_cancellation(self, operation):
        key, thread = operation['requestId'], operation['threadId']
        request = self.request(key)
        old = self.cancellation(key)
        if (request is None or request['threadId'] != thread
                or operation['status'] != 'requested' or operation['kind'] not in ('stop', 'delete')
                or self.chat(thread, 'cancel') is not None
                or (old and old['status'] in ACTIVE_CANCEL + ('deleted', 'stopped'))):
            raise StorageConflict('Отмена не может быть подготовлена')
        self.conn.execute('INSERT OR REPLACE INTO cancellation VALUES (?,?)', (key, encode(operation)))
        self.save_chat(thread, 'cancel', {'requestId': key, 'operationId': operation['operationId']})

    def prepare_cancellation(self, operation, pause=None):
        key, thread = operation['requestId'], operation['threadId']
        old = self.cancellation(key)
        barrier = {'requestId': key, 'operationId': operation['operationId']}
        if (old is None or old['status'] != 'requested' or operation['status'] != 'working'
                or old['threadId'] != thread or old['operationId'] != operation['operationId']
                or old['kind'] != operation['kind'] or old['expected'] != operation['expected']
                or self.chat(thread, 'cancel') != barrier
                or (pause is not None) != (operation['kind'] == 'stop')):
            raise StorageConflict('Команда отмены устарела')
        if pause is not None:
            self.save_chat(thread, 'paused', pause)
        self.conn.execute('UPDATE cancellation SET payload=? WHERE request_id=?', (encode(operation), key))

    def finish_cancellation(self, operation):
        key, thread = operation['requestId'], operation['threadId']
        old = self.cancellation(key)
        barrier = {'requestId': key, 'operationId': operation['operationId']}
        if (old is None or old['threadId'] != thread or old['operationId'] != operation['operationId']
                or old['kind'] != operation['kind'] or old['status'] not in ACTIVE_CANCEL
                or operation['status'] not in ('deleted', 'stopped', 'failed')
                or (operation['status'] != 'failed' and
                    (old['status'] != 'working' or
                     operation['status'] != ('stopped' if old['kind'] == 'stop' else 'deleted')))
                or self.chat(thread, 'cancel') != barrier):
            raise StorageConflict('Операция отмены изменилась')
        self.conn.execute('UPDATE cancellation SET payload=? WHERE request_id=?', (encode(operation), key))
        self.remove_chat(thread, 'cancel')
        self.remove_chat(thread, 'cancel-confirmation')

    def confirm_manual(self, thread, expected_revision, preference):
        old = self.chat(thread, 'manual-mode')
        if (old or {}).get('revision') != expected_revision:
            raise StorageConflict('Ручной режим уже изменился')
        self.save_chat(thread, 'manual-mode', preference)

    def import_request(self, request, journal, cancellation):
        self._insert_request(request)
        key = request['requestId']
        if journal is not None:
            self.conn.execute('INSERT INTO delivery VALUES (?,?)', (key, encode(journal)))
        if cancellation is not None:
            self.conn.execute('INSERT INTO cancellation VALUES (?,?)', (key, encode(cancellation)))
        if journal is None and request['status'] == WAITING:
            self._enqueue(key)


class SQLiteSessionStore(SessionRecords):
    """Keep the existing Access policy and verifier representation."""
    def __init__(self, database):
        self.database = database

    def read(self):
        with self.database.snapshot() as tx:
            return tx.metadata('pairing') or {'sessions': {}}

    @contextmanager
    def edit(self):
        with self.database.transaction() as tx:
            state = tx.metadata('pairing') or {'sessions': {}}
            yield state
            tx.save_metadata('pairing', state)
