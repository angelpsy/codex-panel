"""Small private sidecars for read-only diagnostics in another process."""
import fcntl
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


UI_STATUS = 'ui-status.json'
DESKTOP_STATUS = 'desktop-status.json'


def runtime_directory(database):
    return database.parent / (database.name + '.runtime')


def write_status(directory, name, report):
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(report, stream)
        temporary.replace(directory / name)
    except OSError:
        # Diagnostics must never interfere with Desktop operations.
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def runtime_is_live(directory):
    try:
        with (directory / 'server.lock').open('rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except OSError:
        pass
    return False


def read_status(directory, name):
    try:
        with (directory / name).open(encoding='utf-8') as stream:
            report = json.load(stream)
        return report if isinstance(report, dict) else {}
    except (OSError, ValueError):
        return {}
