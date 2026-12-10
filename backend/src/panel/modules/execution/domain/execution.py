from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Optional, Tuple, Union

from panel.modules.execution.domain.state import WAITING, TERMINAL
from panel.modules.actions.actions import ActionSnapshot
from panel.modules.shared.profile import ExecutionProfile


BASELINE = ('gpt-6-astra', 'medium')
TURN_FINISHED = frozenset(('completed', 'failed', 'interrupted'))


@dataclass(frozen=True)
class ChatRef:
    id: str


@dataclass(frozen=True)
class ActionRequest:
    request_id: str
    chat: ChatRef
    snapshot: ActionSnapshot
    status: str
    created_at: Optional[float] = None
    change_model: bool = True


@dataclass(frozen=True)
class ManualPreference:
    profile: ExecutionProfile
    revision: Optional[str]


@dataclass(frozen=True)
class PauseState:
    chat: ChatRef
    reason: str
    time: float
    turn_id: Optional[str] = None


@dataclass(frozen=True)
class ExecutionSession:
    manual_at_start: object

    def effective(self, requested, manual):
        if manual and manual != self.manual_at_start:
            return manual
        return requested


def group_result(turn_status, *, restored):
    if turn_status == 'completed':
        return 'completed' if restored else 'completed_group'
    return 'failed_restored' if restored else 'failed_group'


def can_join_group(status, requested_profile, group_profile):
    return status == WAITING and requested_profile == group_profile


def can_resume_group(queue_ids, own_ids, running, already_resumed):
    return bool(queue_ids) and queue_ids <= own_ids and not running and not already_resumed


def group_is_finished(members_finished, queue_ids, running):
    return members_finished and not queue_ids and not running


class SessionPhase(str, Enum):
    SELECT = 'select'
    APPLYING = 'applying'
    FEED = 'feed'
    DELIVER = 'deliver'
    OBSERVE = 'observe'
    RESTORE = 'restore'
    RESTORING = 'restoring'
    DONE = 'done'
    HALTED = 'halted'


class DeliveryPhase(str, Enum):
    PREPARED = 'enqueueing'
    QUEUED = 'desktop_queued'
    RUNNING = 'running'
    FINISHING = 'group_finishing'
    COMPLETED = 'completed'
    COMPLETED_GROUP = 'completed_group'
    FAILED_GROUP = 'failed_group'
    FAILED_RESTORED = 'failed_restored'
    CANCELLED = 'cancelled'
    ATTENTION = 'needs_attention'
    OUTCOME_UNKNOWN = 'outcome_unknown'


class TurnOutcome(str, Enum):
    COMPLETED = 'completed'
    FAILED = 'failed'
    INTERRUPTED = 'interrupted'


@dataclass(frozen=True)
class ProfileSelection:
    profile: Optional[ExecutionProfile]
    # Opaque compatibility data participates in equality to preserve old grouping.
    compatibility: object
    change_model: bool = True

    def __bool__(self):
        return self.profile is not None or bool(self.compatibility)

    @property
    def nominal_profile(self):
        if self.profile is None:
            raise KeyError('model')
        return self.profile

    @property
    def settings(self):
        return self.nominal_profile.settings


@dataclass(frozen=True)
class ApplicationIntent:
    selection: ProfileSelection


@dataclass(frozen=True)
class RestorationIntent:
    target: ExecutionProfile
    manual: Optional[ProfileSelection]

    @classmethod
    def for_preference(cls, manual):
        return cls(ExecutionProfile(*(manual.settings if manual else BASELINE)), manual)


@dataclass(frozen=True)
class QueueSession:
    anchor: str
    initial_manual: Optional[ProfileSelection]
    revision: int = -1
    phase: SessionPhase = SessionPhase.SELECT
    not_before: float = 0
    config: Optional[ProfileSelection] = None
    members: Tuple[str, ...] = ()
    completed: Tuple[str, ...] = ()
    resumed: Tuple[Tuple[str, ...], ...] = ()
    missing_since: dict[str, float] = field(default_factory=dict)
    deadline: Optional[float] = None
    cancellation_deadline: Optional[float] = None
    profile_intent: Optional[Union[ApplicationIntent, RestorationIntent]] = None
    effect_generation: Optional[int] = None
    restore_required: bool = True

    def prepare_delivery(self, key):
        if self.phase != SessionPhase.FEED or key in self.members:
            raise ValueError('Delivery cannot be prepared from the current session state')
        return replace(self, phase=SessionPhase.DELIVER, members=self.members + (key,))

    def accept_receipt(self):
        if self.phase != SessionPhase.DELIVER:
            raise ValueError('Delivery receipt has no prepared session')
        return replace(self, phase=SessionPhase.FEED)


@dataclass(frozen=True)
class QueueEntry:
    key: str
    status: str
    prompt: Optional[str]
    config: Optional[ProfileSelection]


@dataclass(frozen=True)
class DeliveryEvidence:
    phase: Optional[Union[DeliveryPhase, str]]
    prompt: Optional[str] = None
    checkpoint: Optional[int] = None
    marker: Optional[str] = None
    target: Optional[tuple] = None
    profile_binding: object = None
    restore_target: Optional[tuple] = None
    queue_id: Optional[str] = None
    turn_id: Optional[str] = None
    turn_status: Optional[Union[TurnOutcome, str]] = None
    cancel_reason: Optional[str] = None
    manual_preserved: Optional[bool] = None
    restoration_error: Optional[str] = None
    error: Optional[str] = None
    stopped_at_phase: Optional[Union[DeliveryPhase, str]] = None
    reconciled_at: Optional[float] = None


    def observed(self, turn, outcome):
        if outcome in TURN_FINISHED and (self.turn_status != outcome or outcome == TurnOutcome.INTERRUPTED):
            return replace(self, phase=DeliveryPhase.FINISHING, turn_id=turn,
                           turn_status=TurnOutcome(outcome))
        if turn and outcome not in TURN_FINISHED and self.phase != DeliveryPhase.RUNNING:
            return replace(self, phase=DeliveryPhase.RUNNING, turn_id=turn)
        return self

    def settled(self, *, restoration=None, error=None):
        phase = DeliveryPhase(group_result(self.turn_status, restored=restoration is not None))
        if restoration is not None:
            return replace(self, phase=phase, restore_target=restoration.target.settings,
                           manual_preserved=bool(restoration.manual))
        return replace(self, phase=phase, restoration_error=error)

    def failed(self, error):
        if self.turn_status in TURN_FINISHED:
            return self.settled(error=str(error))
        if self.phase not in TERMINAL and self.phase != DeliveryPhase.OUTCOME_UNKNOWN:
            return replace(self, phase=DeliveryPhase.ATTENTION, error=str(error),
                           stopped_at_phase=self.phase)
        return None


def can_update_delivery(previous, phase):
    """Preserve terminal turn results while allowing confirmation of restoration."""
    if previous not in TERMINAL:
        return True
    return (previous, phase) in {
        (DeliveryPhase.COMPLETED_GROUP, DeliveryPhase.COMPLETED_GROUP),
        (DeliveryPhase.COMPLETED_GROUP, DeliveryPhase.COMPLETED),
        (DeliveryPhase.FAILED_GROUP, DeliveryPhase.FAILED_GROUP),
        (DeliveryPhase.FAILED_GROUP, DeliveryPhase.FAILED_RESTORED),
    }
