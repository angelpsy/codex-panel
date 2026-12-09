"""Read-only diagnostics for the SQLite runtime."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from panel.adapters.outbound.chat_directory import ChatDirectory
from panel.adapters.outbound.codex_reader import CodexReader
from panel.adapters.outbound.readiness import observe_readiness
from panel.adapters.outbound.runtime_status import DESKTOP_STATUS, UI_STATUS, read_status, runtime_directory, runtime_is_live
from panel.adapters.outbound.sqlite_runtime import SQLiteRecords
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.container import build_read_model
from panel.bootstrap.local_services import build_cancellation
from panel.bootstrap.settings import Settings
from panel.entry.api import DesktopFreshness, PanelCapability, UnavailableReason
from panel.modules.chats.application import ChatQueries
from panel.presentation.read_model import SnapshotCache


def inspect_panel(database, *, settings=None):
    report = {'backend': 'unconfigured' if database is None else 'sqlite', 'readiness': observe_readiness()}
    if database is None:
        return report

    store = SQLiteStore(database)
    with store.snapshot() as tx:
        report.update(tx.diagnostic_summary())
    if settings is None:
        return report

    directory = runtime_directory(database)
    live = runtime_is_live(directory)
    ui = ui_report(read_status(directory, UI_STATUS) if live else {})
    prior = read_status(directory, DESKTOP_STATUS) if live else {}
    snapshot = observe_panel(settings, store)
    desktop, block = desktop_report(snapshot, prior)
    report.update(desktop_data=desktop, ui=ui, command_block=block,
                  blocked_commands=blocked_commands(snapshot, ui))
    return report


def observe_panel(settings, store):
    records = SQLiteRecords(store, runtime_directory(store.path))
    reader = CodexReader(settings.codex_home)
    directory = ChatDirectory(reader.query)
    chats = ChatQueries(directory, records.pins, records.paused)
    cancellation = build_cancellation(settings.root, records.data, settings.codex_home, store)
    queries = build_read_model(reader, directory, chats, lambda: (), records, cancellation,
                               cache=SnapshotCache(notice=lambda message: None))
    return queries.snapshot()


def desktop_report(snapshot, prior):
    sample = asdict(snapshot.desktop)
    observed_at = sample['observed_at']
    block = None
    if sample['freshness'] is not DesktopFreshness.FRESH:
        previous_observation = prior.get('observed_at')
        if observed_at is None and type(previous_observation) in (int, float):
            observed_at = previous_observation
            sample['freshness'] = DesktopFreshness.STALE
        block = (UnavailableReason.STALE_DESKTOP_DATA if observed_at is not None
                 else UnavailableReason.DESKTOP_DATA_UNAVAILABLE)
    elif not snapshot.readiness.ready:
        block = UnavailableReason.DESKTOP_CONTROLS_UNAVAILABLE
    sample['observed_at'] = observed_at
    sample['age_seconds'] = (max(0, sample['checked_at'] - observed_at)
                             if observed_at is not None and sample['checked_at'] is not None else None)
    if snapshot.dependency_error is not None:
        sample['unavailable_database'] = snapshot.dependency_error.database
    return sample, block


def ui_report(sample):
    if type(sample.get('waiting')) is not int:
        return {'status': 'unavailable', 'owner': None, 'waiting': None, 'waiting_for_host_lock': None}
    owner = sample.get('owner')
    owner = {key: owner[key] for key in ('operation', 'thread_id', 'request_id')
             if isinstance(owner.get(key), str)} if isinstance(owner, dict) else None
    waiting_for_host_lock = sample.get('waiting_for_host_lock') is True
    if sample.get('stopping') is True:
        status = 'stopping'
    elif waiting_for_host_lock:
        status = 'waiting_for_host_lock'
    elif owner:
        status = 'held'
    elif sample['waiting']:
        status = 'waiting'
    else:
        status = 'idle'
    return {'status': status, 'owner': owner, 'waiting': sample['waiting'],
            'waiting_for_host_lock': waiting_for_host_lock, 'checked_at': sample.get('checked_at')}


def blocked_commands(snapshot, ui):
    result = []
    ui_busy = ui['status'] in ('held', 'waiting_for_host_lock', 'waiting')
    for command in snapshot.command_availability:
        reason = command.reason
        if reason is None and ui_busy and command.command in (PanelCapability.OPEN_CHAT, PanelCapability.SET_MODE):
            reason = 'desktop_ui_busy'
        if reason is not None:
            result.append({'command': command.command, 'target_id': command.target_id, 'reason': reason})
    return result


def main():
    parser = argparse.ArgumentParser(description='Read panel readiness and active work without executing it.')
    parser.add_argument('--sqlite', type=Path, help='Inspect a panel database or a backup without live Desktop probes')
    args = parser.parse_args()
    settings = Settings.local()
    database = args.sqlite or settings.selected_database()
    try:
        print(json.dumps(inspect_panel(database, settings=settings if args.sqlite is None else None),
                         ensure_ascii=False, indent=2))
    except sqlite3.Error as error:
        parser.exit(1, f'Не удалось прочитать базу панели: {error}\n')
