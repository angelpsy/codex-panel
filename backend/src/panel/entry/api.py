"""Input contract shared by panel transports."""
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional, Union

from panel.modules.chats.application import ChatView

from panel.modules.access.application import AccessDenied, AccessReason, CommandContext, Principal
from panel.modules.execution.application.execution import SubmitAction
from panel.modules.execution.domain.cancellation import CancellationOperation
from panel.modules.shared.errors import ChatNotFound, InvalidRequest, RequestConflict, RequestNotFound
from panel.modules.shared.identifiers import request_uuid


class Reason(Enum):
    INVALID_REQUEST = 'invalid_request'
    RECORD_NOT_FOUND = 'record_not_found'
    CHAT_NOT_FOUND = 'chat_not_found'
    CONFLICT = 'conflict'
    DATA_UNAVAILABLE = 'data_unavailable'
    DESKTOP_COMMAND_FAILED = 'desktop_command_failed'
    TIMEOUT = 'timeout'


class ApiProblem(Exception):
    def __init__(self, reason: Reason, message: str):
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class ChatCommand:
    thread_id: str


@dataclass(frozen=True)
class OpenChat(ChatCommand):
    pass


@dataclass(frozen=True)
class SetMode(ChatCommand):
    mode: str


@dataclass(frozen=True)
class SetPinned(ChatCommand):
    pinned: bool


@dataclass(frozen=True)
class CancelRequest(ChatCommand):
    request_id: str
    kind: str


@dataclass(frozen=True)
class RecheckRequest(ChatCommand):
    request_id: str


@dataclass(frozen=True)
class ReleasePause(ChatCommand):
    pass


@dataclass(frozen=True)
class RetryPending(ChatCommand):
    pass


@dataclass(frozen=True)
class ClearPending(ChatCommand):
    pass


PanelCommand = Union[SubmitAction, OpenChat, SetMode, SetPinned, CancelRequest,
                     ReleasePause, RetryPending, ClearPending, RecheckRequest]


@dataclass(frozen=True)
class Admission:
    request_id: str
    created: bool


@dataclass(frozen=True)
class Cancellation:
    request_id: str
    operation: CancellationOperation


@dataclass(frozen=True)
class Reconciliation:
    outcome: str


@dataclass(frozen=True)
class QueueRetry:
    started: bool


@dataclass(frozen=True)
class QueueClear:
    count: int


@dataclass(frozen=True)
class DependencyError:
    database: str
    path: str
    detail: str


@dataclass(frozen=True)
class Readiness:
    ready: bool
    code: str
    message: str
    observed_at: Optional[float] = None


@dataclass(frozen=True)
class Mode:
    key: str
    icon: str
    label: str
    model: str
    reasoning: str


@dataclass(frozen=True)
class CatalogEntry:
    action_id: str
    label: str
    prompt_name: str
    model: str
    reasoning: str
    binding: dict
    extensions: dict


class DesktopFreshness(str, Enum):
    UNOBSERVED = 'unobserved'
    FRESH = 'fresh'
    STALE = 'stale'


@dataclass(frozen=True)
class DesktopSample:
    freshness: DesktopFreshness
    checked_at: Optional[float] = None
    observed_at: Optional[float] = None


class PanelCapability(str, Enum):
    OPEN_CHAT = 'open_chat'
    SET_MODE = 'set_mode'
    PIN_CHAT = 'pin_chat'
    LAUNCH_ACTION = 'launch_action'
    RELEASE_PAUSE = 'release_pause'
    RETRY_PENDING = 'retry_pending'
    CLEAR_PENDING = 'clear_pending'
    DELETE_QUEUED = 'delete_queued'
    STOP_RUNNING = 'stop_running'
    RECHECK_REQUEST = 'recheck_request'


class UnavailableReason(str, Enum):
    DESKTOP_DATA_UNAVAILABLE = 'desktop_data_unavailable'
    STALE_DESKTOP_DATA = 'stale_desktop_data'
    DESKTOP_CONTROLS_UNAVAILABLE = 'desktop_controls_unavailable'
    CHAT_BUSY = 'chat_busy'
    QUEUE_PAUSED = 'queue_paused'
    QUEUE_NOT_PAUSED = 'queue_not_paused'
    QUEUE_PROCESSING = 'queue_processing'
    NO_PENDING_REQUESTS = 'no_pending_requests'
    PENDING_REQUESTS = 'pending_requests'
    CANCELLATION_IN_PROGRESS = 'cancellation_in_progress'
    CANCEL_OBSERVATION_UNAVAILABLE = 'cancel_observation_unavailable'
    DELETE_MARKER_UNAVAILABLE = 'delete_marker_unavailable'
    NO_CANCELLATION_TARGET = 'no_cancellation_target'
    NO_OUTCOME_TO_RECHECK = 'no_outcome_to_recheck'


@dataclass(frozen=True)
class CommandAvailability:
    command: PanelCapability
    target_id: str
    reason: Optional[UnavailableReason] = None

    @property
    def available(self) -> bool:
        return self.reason is None


@dataclass(frozen=True)
class RunSummary:
    request_id: str
    chat_title: str
    status: str
    details: dict
    cancellation_reason: Optional[UnavailableReason] = None


@dataclass(frozen=True)
class PanelContent:
    modes: tuple[Mode, ...] = ()
    chats: tuple[ChatView, ...] = ()
    actions: tuple[CatalogEntry, ...] = ()
    runs: tuple[RunSummary, ...] = ()
    active_execution_threads: frozenset[str] = frozenset()
    cancelling_threads: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Snapshot:
    epoch: str
    revision: int
    content: PanelContent
    readiness: Readiness
    desktop: DesktopSample = DesktopSample(DesktopFreshness.UNOBSERVED)
    local_revision: Optional[str] = None
    dependency_error: Optional[DependencyError] = None
    command_availability: tuple[CommandAvailability, ...] = ()

    @property
    def observed_at(self) -> Optional[float]:
        return self.desktop.observed_at


class PanelApi:
    def __init__(self, state, chat, request, check_databases, commands, read_boundary, write_boundary):
        self.state = state
        self.chat = chat
        self.request = request
        self.check_databases = check_databases
        self.commands = commands
        self.read_boundary = read_boundary
        self.write_boundary = write_boundary

    @staticmethod
    def require_context(context):
        if not isinstance(context, CommandContext) or not isinstance(context.principal, Principal):
            raise AccessDenied(AccessReason.AUTHENTICATION_REQUIRED)

    def snapshot(self, context) -> Snapshot:
        self.require_context(context)
        with self.read_boundary():
            return self.state()

    def chat_details(self, context, thread_id):
        self.require_context(context)
        with self.read_boundary():
            return self.chat(request_uuid({'id': thread_id}, 'id'))

    def request_prompt(self, context, request_id):
        self.require_context(context)
        with self.read_boundary():
            return self.request(request_uuid({'id': request_id}, 'id'))

    def execute(self, context, command: PanelCommand):
        self.require_context(context)
        try:
            with self.write_boundary():
                return self._execute(command)
        except InvalidRequest as error:
            raise ApiProblem(Reason.INVALID_REQUEST, str(error)) from error
        except RequestConflict as error:
            raise ApiProblem(Reason.CONFLICT, str(error) or 'Desktop занят другой операцией') from error
        except ChatNotFound as error:
            raise ApiProblem(Reason.CHAT_NOT_FOUND, str(error)) from error

    def _execute(self, command):
        thread = self._checked_thread(command.thread_id)
        commands = self.commands()
        if isinstance(command, SubmitAction):
            key = request_uuid({'requestId': command.request_id}, 'requestId')
            return Admission(key, commands.submit(replace(command, request_id=key, thread_id=thread)))
        if isinstance(command, CancelRequest):
            key = request_uuid({'requestId': command.request_id}, 'requestId')
            return Cancellation(key, commands.cancel(key, thread, command.kind))
        if isinstance(command, RecheckRequest):
            key = request_uuid({'requestId': command.request_id}, 'requestId')
            try:
                return Reconciliation(commands.recheck(key, thread))
            except RequestNotFound as error:
                raise ApiProblem(Reason.RECORD_NOT_FOUND, 'Запрос не найден') from error
        if isinstance(command, SetMode):
            return commands.mode(thread, command.mode)
        if isinstance(command, OpenChat):
            return commands.open(thread)
        if isinstance(command, SetPinned):
            return commands.pin(thread, command.pinned)
        if isinstance(command, ReleasePause):
            return commands.unpause(thread)
        if isinstance(command, RetryPending):
            return QueueRetry(commands.manage(thread).started)
        if isinstance(command, ClearPending):
            return QueueClear(commands.manage(thread, clear=True).cancelled)
        raise TypeError('Unsupported panel command')

    def _checked_thread(self, value):
        thread = request_uuid({'threadId': value}, 'threadId')
        self.check_databases()
        return thread

    def validate_chat_target(self, context, thread):
        self.require_context(context)
        try:
            with self.write_boundary():
                self._checked_thread(thread)
        except InvalidRequest as error:
            raise ApiProblem(Reason.INVALID_REQUEST, str(error)) from error
