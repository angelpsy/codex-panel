"""Classify cancellation targets from observed evidence, never from UI guesses."""
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from panel.modules.execution.domain.execution import TURN_FINISHED


@dataclass(frozen=True)
class CancellationTarget:
    kind: str
    queue_id: Optional[str] = None
    turn_id: Optional[str] = None
    turn_status: Optional[str] = None


@dataclass(frozen=True)
class CancellationOperation:
    """Older read-only guard records may contain only the operation identity and expiry."""

    operation_id: str
    status: str
    request_id: Optional[str] = None
    thread: Optional[str] = None
    kind: Optional[str] = None
    expected: Optional[CancellationTarget] = None
    created_at: Optional[float] = None
    ui_title: Optional[str] = None
    expires_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None

    @property
    def requires_pause(self):
        return self.kind == 'stop'


@dataclass(frozen=True)
class CancellationBarrier:
    request_id: str
    operation_id: str


class CancellationBlock(str, Enum):
    MARKER_NOT_VISIBLE = 'marker_not_visible'


@dataclass(frozen=True)
class CancellationAvailability:
    kind: Optional[str] = None
    reason: Optional[str] = None
    block: Optional[CancellationBlock] = None


def target(matches, queued, queue_id, outcome=None, active_turn=None):
    if len(matches) > 1 or (matches and queued):
        return CancellationTarget('unknown')
    if matches:
        turn = next(iter(matches))
        if outcome == 'inProgress' and active_turn == turn:
            return CancellationTarget('running', turn_id=turn)
        if outcome in TURN_FINISHED:
            return CancellationTarget('finished', turn_id=turn, turn_status=outcome)
        return CancellationTarget('unknown')
    return CancellationTarget('queued', queue_id=queue_id) if queued else CancellationTarget('absent')
