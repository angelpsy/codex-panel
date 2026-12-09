"""Read-only Codex data boundary with the panel's existing reconnect policy."""
import sqlite3
import time

from panel.adapters.outbound import codex_data
class DataUnavailable(sqlite3.OperationalError):
    def __init__(self, home, database, cause):
        self.database = database
        self.path = str(home / database)
        self.cause = str(cause)
        super().__init__('Данные Codex временно недоступны: ' + database)


class CodexReader:
    def __init__(self, home):
        self.home = home

    def query(self, database, sql, args=()):
        for attempt in range(2):
            try:
                return codex_data.query(self.home, database, sql, args, timeout=.4, mappings=True)
            except sqlite3.OperationalError as error:
                if attempt:
                    raise DataUnavailable(self.home, database, error) from error
                time.sleep(.1)

    def check(self):
        for name, table in codex_data.DB_TABLES.items():
            self.query(name, 'select 1 from ' + table + ' limit 0')
