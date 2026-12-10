"""Typed writes owned by Execution. Adapters choose the transaction and encoding."""
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from panel.modules.shared.errors import RequestConflict
from panel.modules.execution.domain.execution import ProfileSelection, SessionPhase


@dataclass(frozen=True)
class RequestIdentity:
    thread: str
    action_id: str
    change_model: bool = True


@dataclass(frozen=True)
class RemovalCandidate:
    checkpoint: tuple[int, ...]
    since: float


@dataclass(frozen=True)
class RecoveryState:
    request_id: str
    thread: str
    status: str
    error: Optional[str] = None
    desktop_status: Optional[str] = None
    observed_turn_id: Optional[str] = None
    absent_since: Optional[float] = None
    removal_candidate: Optional[RemovalCandidate] = None


class StorageConflict(RequestConflict):
    """A stale revision, duplicate identity, or incompatible state."""


@dataclass(frozen=True)
class ManualProfileIntent:
    thread: str
    operation_id: str
    selection: ProfileSelection


class EffectKind(Enum):
    APPLY_PROFILE = 'переключения профиля'
    SEND_MESSAGE = 'отправки в Desktop'
    RESUME_QUEUE = 'возобновления очереди'
    RESTORE_PROFILE = 'возврата профиля'
    MANUAL_PROFILE = 'ручной смены профиля'


@dataclass(frozen=True)
class EffectContext:
    generation: int
    manual: Optional[ProfileSelection]
    paused: bool = False
    cancelling: bool = False

    def permits(self, kind: EffectKind) -> bool:
        return not self.cancelling and (not self.paused or kind is EffectKind.MANUAL_PROFILE)


@dataclass(frozen=True)
class QueueEffect:
    kind: EffectKind
    context: EffectContext
    request_id: Optional[str] = None
    queue_signature: tuple[str, ...] = ()

    @property
    def prepared_phase(self) -> SessionPhase:
        return {
            EffectKind.APPLY_PROFILE: SessionPhase.APPLYING,
            EffectKind.SEND_MESSAGE: SessionPhase.DELIVER,
            EffectKind.RESUME_QUEUE: SessionPhase.OBSERVE,
            EffectKind.RESTORE_PROFILE: SessionPhase.RESTORING,
        }[self.kind]


class StaleExternalEffect(StorageConflict):
    """The chat changed since the effect was planned."""

    def __init__(self, kind: EffectKind):
        super().__init__(f'Состояние чата изменилось до {kind.value}')


class ReplacedEffectSession(StorageConflict):
    """The durable session no longer owns the effect."""


@dataclass(frozen=True)
class StopPause:
    thread: str
    request_id: str
    created_at: float


@dataclass(frozen=True)
class CancellationConfirmation:
    request_id: str
    operation_id: str
    deadline: float
    not_before: float
    absent_since: Optional[float] = None
