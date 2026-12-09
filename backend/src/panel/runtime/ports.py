"""Runtime-owned inputs for scheduling persisted work."""
from dataclasses import dataclass
from typing import ContextManager, Iterable, Optional, Protocol


@dataclass(frozen=True)
class QueueWork:
    request_id: str
    thread_id: str


@dataclass(frozen=True)
class SavedWork:
    anchor: QueueWork
    not_before: float


@dataclass(frozen=True)
class RecoveryCandidate:
    work: QueueWork
    observation_only: bool


class WorkStore(Protocol):
    def next_pending(self, thread: str) -> Optional[QueueWork]: ...
    def recovery_candidates(self) -> Iterable[RecoveryCandidate]: ...
    def session(self, thread: str) -> Optional[SavedWork]: ...
    def due(self, now: float) -> Iterable[str]: ...
    def unsent(self, request_id: str) -> bool: ...
    def mark_attention(self, request_id: str, error: str) -> None: ...


class WorkLeaseManager(Protocol):
    def scheduling(self, thread: str) -> ContextManager[bool]: ...
    def prepare_worker(self, request_id: str) -> None: ...
    def worker(self, request_id: str) -> ContextManager[bool]: ...


@dataclass(frozen=True)
class UIActivity:
    operation: str
    thread_id: Optional[str] = None
    request_id: Optional[str] = None


@dataclass(frozen=True)
class UIStatus:
    owner: Optional[UIActivity]
    waiting: int
    waiting_for_host_lock: bool
    stopping: bool
    checked_at: float
