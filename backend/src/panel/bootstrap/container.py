"""The application composition root; consumers receive only their dependencies."""
from dataclasses import asdict, dataclass
from functools import partial
import sqlite3
import threading
from typing import Callable
import time

from panel.adapters.outbound.desktop import DesktopClient
from panel.adapters.outbound.admission import FileCatalog
from panel.adapters.outbound.api_errors import read_errors, write_errors
from panel.adapters.outbound.chat_controls import MODE_DISPLAY, MODE_VALUES, open_chat, switch_profile
from panel.adapters.outbound.chat_directory import ChatDirectory, ORDINARY_CHAT
from panel.adapters.outbound.codex_reader import CodexReader, DataUnavailable
from panel.adapters.outbound.commands import Controls, Scheduling
from panel.adapters.inbound.http import handler_type
from panel.adapters.outbound.local_token import LocalCredentials
from panel.adapters.outbound.preferences import PreferencesStore
from panel.adapters.outbound.queue import CliDelivery, DesktopControl
from panel.adapters.outbound.readiness import observe_readiness
from panel.adapters.outbound.desktop_observation import DesktopObservations
from panel.adapters.outbound.runtime_store import SQLiteWorkStore
from panel.adapters.outbound.runtime_status import DESKTOP_STATUS, UI_STATUS, write_status
from panel.adapters.outbound.sqlite_runtime import SQLiteRecords, SQLiteStepStore, SQLiteQueueAdministration
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.modules.access.application import AccessPolicy, CommandContext, Principal
from panel.entry.api import PanelApi, PanelCommand
from panel.modules.chats.application import ChatCommands, ChatQueries
from panel.entry.commands import Commands
from panel.modules.execution.application.execution import ExecutionCommands, QueueCoordinator, reconcile, repair
from panel.bootstrap.local_services import build_access, build_cancellation
from panel.presentation.read_model import PanelReadModel, SnapshotCache
from panel.runtime.executors import ThreadWorkers
from panel.runtime.services import LOGGER, PanelRuntime
from panel.runtime.tasks import DesktopTasks
from panel.runtime.ports import UIActivity
from panel.runtime.ui_arbiter import DesktopUIArbiter


@dataclass(frozen=True)
class PanelComponents:
    settings: object
    runtime: PanelRuntime
    commands: Commands
    queries: PanelReadModel
    chats: ChatQueries
    desktop_data: CodexReader
    credentials: LocalCredentials
    sessions: object
    cancellation: object
    request_prompt: Callable[[str], str]


@dataclass(frozen=True)
class PanelApplication(PanelComponents):
    handler: type
    api: PanelApi
    access: AccessPolicy

    def execute_local(self, command: PanelCommand):
        """Trusted in-process entry on the already assembled application."""
        return self.api.execute(CommandContext(Principal.LOCAL_OPERATOR), command)


def build_read_model(reader, directory, chats, actions, records, cancellation, *, cache=None):
    return PanelReadModel(cache=cache if cache is not None else SnapshotCache(), check=lambda: reader.check(),
                          modes=lambda: [(key, *MODE_DISPLAY[key], model, effort)
                                         for key, (model, effort, *_ui) in MODE_VALUES.items()],
                          chats=lambda **filters: chats.recent(**filters), actions=actions, records=records,
                          cancellation_view=cancellation.view, title=directory.title,
                          readiness=lambda: observe_readiness(), now=time.time,
                          unavailable_error=DataUnavailable,
                          recoverable_errors=(OSError, ValueError, KeyError, sqlite3.Error), logger=LOGGER,
                          capture=records.capture)


def build_components(settings, *, publish_runtime=False):
    if settings.database is None:
        raise ValueError('SQLite database required')
    database = SQLiteStore(settings.database)
    database.upgrade_sessions()
    reader = CodexReader(settings.codex_home)
    query = lambda db, sql, args=(): reader.query(db, sql, args)
    directory = ChatDirectory(query)
    catalog = FileCatalog(settings.root, development=settings.development)
    admission_lock, stop = threading.Lock(), threading.Event()

    def desktop_factory(thread):
        return DesktopClient(thread, root=settings.root, home=settings.codex_home)

    records = SQLiteRecords(database, settings.data)
    queue = SQLiteQueueAdministration(records)
    work = SQLiteWorkStore(records)
    tasks = DesktopTasks()
    def publish_ui(status):
        write_status(settings.data, UI_STATUS, asdict(status))

    def publish_desktop(sample):
        write_status(settings.data, DESKTOP_STATUS, asdict(sample))

    ui = DesktopUIArbiter(settings.root / '.local', on_status=publish_ui if publish_runtime else None)
    executor = ThreadWorkers(tasks, ui)
    credentials = LocalCredentials(records.token)
    pins = records.pins
    enqueue_cancel = lambda key, run: tasks.submit('cancel', key, run, key)
    def cancellation_ui(operation):
        return ui.acquire(timeout=20, activity=UIActivity('cancellation', operation.thread, operation.request_id))

    def repair_work():
        repair(records, time, managed=work.session,
               confirming=lambda thread, op: cancellation.records.confirmation(thread, op.operation_id) is not None)
    def run_queue(thread, anchor):
        desktop = desktop_factory(thread)
        navigation = lambda: ui.acquire(activity=UIActivity('queue', thread, anchor))
        QueueCoordinator(thread, DesktopControl(desktop), DesktopObservations(desktop.query),
                         SQLiteStepStore(records, thread), CliDelivery(settings.cli),
                         navigation, time, stop.is_set).run_ready(anchor)

    sessions = build_access(database)
    cancellation = build_cancellation(settings.root, settings.data, settings.codex_home, database,
                                      enqueue=enqueue_cancel, navigation=cancellation_ui)
    observation = DesktopObservations(query)

    def reconcile_request(key, thread=None):
        return reconcile(key, records, observation, time, thread=thread)

    runtime = PanelRuntime(work=work, queue=queue, leases=records.leases, executor=executor,
                           run_queue=run_queue, repair=repair_work,
                           reconcile=reconcile_request,
                           check_databases=lambda: reader.check(), readiness=lambda: bool(observe_readiness()['ready']),
                           admission_lock=admission_lock, stop=stop, clock=time, unavailable_error=DataUnavailable,
                           poll_cancellations=cancellation.schedule_due)
    chats = ChatQueries(directory, pins, queue.paused)
    preferences = PreferencesStore(pins, query, ORDINARY_CHAT, database)
    controls = Controls(lambda mode: isinstance(mode, str) and mode in MODE_VALUES,
                        lambda thread, mode: switch_profile(ui, desktop_factory(thread), preferences, thread, mode),
                        lambda thread: open_chat(ui, thread))
    execution_commands = ExecutionCommands(
        records, catalog, lambda thread: chats.get(thread), controls,
        Scheduling(lambda: runtime.reap_workers(), lambda thread: runtime.schedule(thread),
                   lambda thread: runtime.worker_active(thread)),
        queue, cancellation, admission_lock, time.time, reconcile_request,
    )
    commands = Commands(execution_commands, ChatCommands(chats, preferences, controls.open, admission_lock))
    if publish_runtime:
        write_status(settings.data, DESKTOP_STATUS, {})
    cache = SnapshotCache(on_sample=publish_desktop if publish_runtime else None)
    queries = build_read_model(reader, directory, chats, catalog.actions, records, cancellation, cache=cache)
    return PanelComponents(settings, runtime, commands, queries, chats, reader, credentials, sessions, cancellation, records.prompt)


def build_application(settings, *, publish_runtime=False):
    components = build_components(settings, publish_runtime=publish_runtime)
    access = AccessPolicy(components.credentials.verify, lambda: components.sessions)
    api = PanelApi(state=lambda: components.queries.snapshot(), chat=lambda thread: components.chats.get(thread),
                   request=components.request_prompt,
                   check_databases=lambda: components.desktop_data.check(), commands=lambda: components.commands,
                   read_boundary=partial(read_errors, DataUnavailable),
                   write_boundary=partial(write_errors, DataUnavailable, LOGGER))
    return PanelApplication(**vars(components), handler=handler_type(settings.frontend_assets(), access, api, LOGGER),
                            api=api, access=access)
