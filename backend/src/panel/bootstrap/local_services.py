"""Small shared composition roots for HTTP, pair and the external UI guard."""
from pathlib import Path
import time
import uuid

from panel.adapters.outbound import codex_data
from panel.adapters.outbound.desktop import DesktopClient
from panel.adapters.outbound.desktop_observation import DesktopObservations
from panel.adapters.outbound.pairing import Credentials
from panel.adapters.outbound.cancel import CancellationFiles, CancelExecution
from panel.adapters.outbound.cancellation_service import CancellationService
from panel.adapters.outbound.sqlite_runtime import SQLiteCancellation, SQLiteRecords
from panel.adapters.outbound.sqlite_store import SQLiteSessionStore
from panel.modules.access.application import AccessService


def build_access(database):
    return AccessService(SQLiteSessionStore(database), Credentials(), time.time)


def build_cancellation(root, data, home, database=None, *, enqueue=None, navigation=None):
    root, data, home = Path(root), Path(data), Path(home)
    records = SQLiteCancellation(SQLiteRecords(database, data)) if database is not None else CancellationFiles(data)

    def query(database, sql, args):
        return codex_data.query(home, database, sql, args)

    def dispatch(rid, run):
        if enqueue is not None:
            return enqueue(rid, run)
        raise RuntimeError('Cancellation requires the SQLite panel runtime')

    def effects(rid, locate, *, observe_only=False):
        thread = records.request(rid)['threadId']
        cycle = None if observe_only else DesktopClient(thread, root=root, home=home)
        result = CancelExecution(records, rid, cycle, locate, query, [str(root), str(data), str(home)])
        if database is not None:
            result.guard_backend = ['--sqlite', str(database.path)]
        return result

    return CancellationService(records=records, query=query, observation=DesktopObservations(query),
                               dispatch=dispatch, effects=effects,
                               navigation=navigation,
                               clock=time, new_id=lambda: str(uuid.uuid4()), check_barrier=database is not None)
