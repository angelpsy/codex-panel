from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.container import build_application
from panel.bootstrap.settings import Settings


def sqlite_settings(data, **options):
    data.mkdir(parents=True, exist_ok=True)
    database = data / 'fixture.sqlite'
    SQLiteStore(database).initialize()
    return replace(Settings.local(), data=data, database=database, **options)


class SQLitePanelTestCase(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.app = build_application(sqlite_settings(Path(data.name)))
        self.addCleanup(self.app.runtime.join)
        self.addCleanup(self.app.runtime.stop_admitting)

    @property
    def database(self):
        return SQLiteStore(self.app.settings.database)

    def seed_request(self, key, journal=None, **fields):
        with self.database.transaction() as tx:
            tx.import_request({'threadId': 'chat', 'status': 'waiting_for_chat',
                               'actionId': 'review-behavior', 'createdAt': 1,
                               'requestId': key, **fields}, journal, None)

    def request(self, key):
        with self.database.snapshot() as tx:
            return tx.request(key)

    @contextmanager
    def using_panel(self, **settings):
        previous = self.app
        if 'data' in settings:
            store = SQLiteStore(settings['data'] / 'fixture.sqlite')
            store.initialize()
            settings['database'] = store.path
        self.app = build_application(replace(previous.settings, **settings))
        try:
            yield
        finally:
            self.app.runtime.stop_admitting()
            self.app.runtime.join()
            self.app = previous
