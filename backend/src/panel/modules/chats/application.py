"""Ordinary chat queries. The directory owns source-specific filtering and order."""
from dataclasses import dataclass
from typing import Optional, Protocol
from panel.modules.shared.errors import InvalidRequest, RequestConflict


CHAT_LIMIT = 5


@dataclass(frozen=True)
class ChatSelection:
    pinned_first: tuple[str, ...]
    limit: int


@dataclass(frozen=True)
class ChatMetadata:
    id: str
    title: Optional[str]
    model: Optional[str] = None
    reasoning: Optional[str] = None


@dataclass(frozen=True)
class ChatView:
    metadata: ChatMetadata
    busy: bool = False
    pinned: bool = False
    paused: bool = False

    @property
    def title(self):
        return self.metadata.title


class ChatDirectory(Protocol):
    def metadata(self, thread: str) -> ChatMetadata: ...
    def recent_ids(self, selection: ChatSelection) -> list: ...
    def active(self, thread: str) -> bool: ...
    def queued(self, thread: str) -> bool: ...


class PinStore(Protocol):
    def pinned(self) -> list: ...
    def existing(self, ids: list) -> set: ...
    def save_pins(self, ids: list) -> None: ...


__all__ = ['ChatDirectory', 'ChatSelection', 'ChatMetadata', 'ChatView', 'PinStore', 'ChatQueries', 'ChatCommands']


def get_chat(thread, directory, pinned, paused):
    chat = directory.metadata(thread)
    # Read both sources as before so a missing queue source cannot look healthy.
    active = directory.active(thread)
    queued = directory.queued(thread)
    return ChatView(chat, busy=active or queued, pinned=thread in pinned(), paused=paused(thread))


def list_chats(directory, pins, get_chat):
    return [get_chat(thread) for thread in directory.recent_ids(ChatSelection(tuple(pins), CHAT_LIMIT))]


class ChatQueries:
    def __init__(self, directory: ChatDirectory, pinned, paused):
        self.directory, self.pinned, self.paused = directory, pinned, paused

    def get(self, thread):
        return get_chat(thread, self.directory, self.pinned, self.paused)

    def recent(self, *, local=None):
        if local is None:
            return list_chats(self.directory, self.pinned(), self.get)
        pins = list(local.pins)
        return list_chats(self.directory, pins,
                          lambda thread: get_chat(thread, self.directory, lambda: pins, local.paused))


class ChatCommands:
    def __init__(self, queries: ChatQueries, pins: PinStore, navigate, lock):
        self.queries, self.pins, self.navigate, self.lock = queries, pins, navigate, lock

    def open(self, thread):
        self.queries.get(thread)
        self.navigate(thread)

    def pin(self, thread, pinned):
        with self.lock:
            pin(thread, pinned, self.pins, self.queries.get)


def pin(thread, pinned, store, chats):
    if type(pinned) is not bool:
        raise InvalidRequest('Неверное значение закрепления')
    if pinned:
        chats(thread)
    ids = store.pinned()
    if pinned and thread in ids:
        return
    ids = [item for item in ids if item != thread]
    if pinned:
        if ids:
            valid = store.existing(ids)
            ids = [item for item in ids if item in valid]
        if len(ids) >= CHAT_LIMIT:
            raise RequestConflict('Можно закрепить не больше пяти чатов')
        ids.insert(0, thread)
    store.save_pins(ids)
