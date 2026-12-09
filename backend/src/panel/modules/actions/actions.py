from dataclasses import dataclass
from typing import Optional
from panel.modules.shared.profile import ExecutionProfile


@dataclass(frozen=True)
class ActionSnapshot:
    action_id: str
    prompt: str
    profile: Optional[ExecutionProfile]
    content_digest: Optional[str] = None
