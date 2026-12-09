"""Local entry points used by mise and the Hammerspoon cancellation guard."""
from pathlib import Path
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.local_services import build_access, build_cancellation


def pair(database):
    store = SQLiteStore(database)
    with store.snapshot() as tx:
        marker = tx.metadata('import')
        if marker is None or marker.get('quarantined') != {}:
            raise ValueError('SQLite requires a verified import without quarantined records')
    print('Код сопряжения: ' + build_access(store).issue())
    print('Введите его на странице панели. Срок действия — 5 минут, до 10 попыток.')


def cancellation(args):
    if not args or args[0] != '--guard' or len(args) < 6:
        print('Cancellation is handled by the SQLite panel runtime. This command only verifies the guard.')
        return 1
    _, root, data, home, rid, *rest = args

    database = None
    if '--sqlite' in rest:
        index = rest.index('--sqlite')
        if index + 1 >= len(rest):
            return 1
        database = SQLiteStore(Path(rest[index + 1]).resolve())
        del rest[index:index+2]
    if not rest:
        return 1
    service = build_cancellation(Path(root), Path(data), Path(home), database)
    try:
        service.guard(rid, rest[0], rest[1] if len(rest) > 1 else 'marker')
        print('OK')
    except Exception as error:
        print(str(error))
        return 1
    return 0
