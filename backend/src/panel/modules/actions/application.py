"""Catalog boundary for immutable action snapshots."""
from dataclasses import dataclass
from typing import Protocol

from panel.modules.actions.actions import ActionSnapshot


@dataclass(frozen=True)
class ResolvedAction:
    snapshot: ActionSnapshot
    binding: object


class ActionCatalog(Protocol):
    def resolve(self, action_id: str) -> ResolvedAction: ...


__all__ = ['ActionCatalog', 'ResolvedAction', 'ActionSnapshot']
