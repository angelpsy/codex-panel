"""Offline rehearsal of a legacy panel snapshot. It never starts workers."""
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re

from panel.adapters.outbound.sqlite_store import EFFECT_GENERATION_PREFIX, SQLiteStore
from panel.modules.execution.domain.state import TERMINAL, WAITING, terminal_status

THREAD_FILE = re.compile(r'thread-(.+)-(paused|cancel|manual-mode|manual-intent)\.json')
SIDECARS = ('request.json', 'ui-cycle.json', 'cancel.json')


@dataclass(frozen=True)
class CapturedFile:
    content: bytes
    ctime: float
    mtime: float


def capture(source):
    if not source.is_dir():
        raise ValueError('Legacy directory is unavailable')
    files = {}
    for path in sorted(source.glob('*')) + sorted(source.glob('*/*')):
        name = path.name
        if not (name == 'token' and path.parent == source
                or name.endswith('.json') or '.json.' in name and not name.endswith('.tmp')):
            continue
        if path.is_symlink() or (path.parent != source and path.parent.is_symlink()):
            raise ValueError('Symlink in migration input')
        if not path.is_file():
            continue
        before = path.stat()
        content = path.read_bytes()
        after = path.stat()
        if (before.st_ino, before.st_ctime_ns, before.st_mtime_ns, before.st_size) != (
                after.st_ino, after.st_ctime_ns, after.st_mtime_ns, after.st_size):
            raise ValueError('Legacy data changed during capture')
        files[path.relative_to(source).as_posix()] = CapturedFile(content, before.st_ctime, before.st_mtime)
    return files


def private_write(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as output:
        output.write(content)


def snapshot_legacy(source, destination):
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if destination == source or source in destination.parents:
        raise ValueError('Snapshot must be outside the active data directory')
    files = capture(source)
    if files != capture(source):
        raise ValueError('Legacy data changed between reads')
    destination.mkdir(mode=0o700)
    manifest = {}
    for name, saved in files.items():
        path = destination / name
        if path.parent != destination:
            path.parent.mkdir(mode=0o700, exist_ok=True)
        private_write(path, saved.content)
        manifest[name] = {'sha256': hashlib.sha256(saved.content).hexdigest(),
                          'ctime': saved.ctime, 'mtime': saved.mtime}
    private_write(destination / 'snapshot-manifest.json', json.dumps(manifest, sort_keys=True).encode())
    return len(files)


def load_snapshot(root):
    root = Path(root)
    manifest_bytes = (root / 'snapshot-manifest.json').read_bytes()
    manifest = json.loads(manifest_bytes)
    files = capture(root)
    files.pop('snapshot-manifest.json')
    if files.keys() != manifest.keys():
        raise ValueError('Snapshot inventory differs from its manifest')
    for name, file in files.items():
        if hashlib.sha256(file.content).hexdigest() != manifest[name]['sha256']:
            raise ValueError('Snapshot content differs from its manifest')
    return {name: item.content for name, item in files.items()}, manifest, hashlib.sha256(manifest_bytes).hexdigest()


def _object(raw):
    value = json.loads(raw)
    if type(value) is not dict:
        raise ValueError('Expected JSON object')
    return value


def classify(files, manifest):
    requests, chats, metadata = [], {}, {}
    quarantined = Counter()
    historical_aliases = 0
    keys = {name.split('/')[0] for name in files
            if '/' in name and name.split('/')[1] in SIDECARS}
    for key in sorted(keys):
        try:
            path = key + '/request.json'
            request = _object(files[path])
            if (request['requestId'] != key or not isinstance(request['threadId'], str)
                    or not isinstance(request['actionId'], str) or not isinstance(request['status'], str)):
                raise ValueError('Request identity mismatch')
            related = []
            historical_alias = False
            for filename in SIDECARS[1:]:
                raw = files.get(f'{key}/{filename}')
                record = _object(raw) if raw is not None else None
                if record is not None:
                    if record.get('threadId', request['threadId']) != request['threadId']:
                        raise ValueError('Sidecar chat mismatch')
                    if record.get('requestId', key) != key:
                        # Legacy test runs attached an already finished cycle to a panel request.
                        # Preserve both identities. Never extend this exception to active records.
                        if (filename != 'ui-cycle.json' or request['status'] not in TERMINAL
                                or record.get('phase') != request['status']
                                or record.get('threadId') != request['threadId']):
                            raise ValueError('Sidecar identity mismatch')
                        historical_alias = True
                related.append(record)
            created = request.get('createdAt', manifest[path]['ctime'])
            if type(created) not in (int, float) or not math.isfinite(created):
                raise ValueError('Invalid request order')
            requests.append((created, key, request, *related))
            historical_aliases += historical_alias
        except (KeyError, ValueError, UnicodeError):
            quarantined['request_or_sidecar'] += 1

    for name, raw in files.items():
        if '/' in name:
            continue
        try:
            if name == 'pairing.json':
                state = _object(raw)
                sessions = state['sessions']
                if not isinstance(sessions, dict) or any(
                        type(expiry) not in (int, float) or not math.isfinite(expiry)
                        for expiry in sessions.values()):
                    raise ValueError('Invalid session verifier store')
                metadata['pairing'] = state
            elif name == 'pinned-chats.json':
                pins = json.loads(raw)
                if not isinstance(pins, list) or any(not isinstance(pin, str) for pin in pins):
                    raise ValueError('Invalid pins')
                metadata['pins'] = pins
            elif name == 'token':
                metadata['bearer'] = raw.decode().strip()
            else:
                match = THREAD_FILE.fullmatch(name)
                if match:
                    chats[match.groups()] = _object(raw)
        except (KeyError, ValueError, UnicodeError):
            quarantined['preferences_or_access'] += 1
    return sorted(requests, key=lambda row: row[:2]), chats, metadata, quarantined, historical_aliases


def import_snapshot(snapshot, database):
    files, manifest, fingerprint = load_snapshot(snapshot)
    rows, chats, metadata, quarantined, historical_aliases = classify(files, manifest)
    database = SQLiteStore(database)
    if database.path.is_symlink():
        raise ValueError('SQLite destination must not be a symlink')
    if not database.path.exists():
        database.initialize()
    if database.path.stat().st_mode & 0o077:
        raise ValueError('SQLite destination must be private')

    with database.transaction() as tx:
        imported = tx.metadata('import')
        marker = {'fingerprint': fingerprint, 'quarantined': dict(quarantined)}
        if imported is None:
            if any(tx.conn.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
                   for table in ('requests', 'chat_state', 'metadata', 'retained_files')):
                raise ValueError('Destination already holds panel state')
            for _, _, request, journal, cancel in rows:
                tx.import_request(request, journal, cancel)
                tx.save_metadata('modified:' + request['requestId'], manifest[request['requestId'] + '/request.json']['mtime'])
            for (thread, kind), value in chats.items():
                tx.save_chat(thread, kind, value)
            for key, value in metadata.items():
                tx.save_metadata(key, value)
            tx.conn.executemany('INSERT INTO retained_files VALUES (?,?)', files.items())
            tx.save_metadata('import', marker)
        elif imported != marker:
            raise ValueError('Destination was imported from a different snapshot')

        if dict(tx.conn.execute('SELECT path,content FROM retained_files')) != files:
            raise ValueError('Archived evidence differs from snapshot')
        if tx.request_keys() != [row[1] for row in rows]:
            raise ValueError('Request order or identity differs from snapshot')
        for _, key, request, journal, cancel in rows:
            if (tx.request(key), tx.delivery(key), tx.cancellation(key)) != (request, journal, cancel):
                raise ValueError('Execution evidence differs from snapshot')
        expected_work = [key for _, key, request, journal, _ in rows
                         if journal is None and request['status'] == WAITING]
        if tx.work_keys() != expected_work:
            raise ValueError('Work inventory does not match delivery evidence')
        actual_chats = {(thread, kind): json.loads(payload)
                        for thread, kind, payload in tx.conn.execute('SELECT thread, kind, payload FROM chat_state')}
        if actual_chats != chats:
            raise ValueError('Chat preferences differ from snapshot')
        actual_metadata = {key: json.loads(payload)
                           for key, payload in tx.conn.execute(
                               "SELECT key, payload FROM metadata WHERE key != 'import' "
                               "AND key NOT LIKE 'modified:%' AND key NOT LIKE ?", (EFFECT_GENERATION_PREFIX + '%',)
                           )}
        if actual_metadata != metadata:
            raise ValueError('Access or pins differ from snapshot')
        if tx.conn.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Database has inconsistent foreign keys')
        if tx.conn.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise ValueError('SQLite integrity check failed')

    projected = Counter(terminal_status(request['status'], (journal or {}).get('phase')) for _, _, request, journal, _ in rows)
    return dict(files=len(files), requests=len(rows), deliveries=sum(row[3] is not None for row in rows),
                cancellations=sum(row[4] is not None for row in rows),
                unresolved_deliveries=sum(row[3] is not None and row[3].get('phase') in
                                          ('enqueueing', 'needs_attention') for row in rows),
                candidate_work=len(expected_work), chat_records=len(chats),
                pauses=sum(kind == 'paused' for _, kind in chats),
                pins=len(metadata.get('pins', [])), sessions=len(metadata.get('pairing', {}).get('sessions', {})),
                bearer_present='bearer' in metadata, quarantined=dict(quarantined),
                repeated=imported is not None, historical_delivery_aliases=historical_aliases,
                request_statuses=dict(projected))
