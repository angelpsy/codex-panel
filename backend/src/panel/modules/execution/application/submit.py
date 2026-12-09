"""Accept an action independently of the command transport.

The caller holds the admission lock across acceptance and worker scheduling.
"""
from dataclasses import dataclass
from panel.modules.execution.domain.execution import ActionRequest, ChatRef
from panel.modules.shared.errors import RequestConflict
from panel.modules.execution.domain.state import WAITING
from panel.modules.actions.application import ActionCatalog
from panel.modules.execution.application.execution_ports import RequestAdmission


@dataclass(frozen=True)
class SubmitAction:
    request_id: str
    thread_id: str
    action_id: str


def accept_action(command: SubmitAction, store: RequestAdmission,
                  catalog: ActionCatalog, chats, now):
    rid = command.request_id
    tid = command.thread_id
    old = store.identity(rid)
    if old is not None:
        if old.thread != tid or old.action_id != command.action_id:
            raise RequestConflict('requestId уже использован')
        return False
    c = chats(tid)
    if store.paused(tid):
        raise RequestConflict('Очередь намеренно приостановлена. Удалите оставшиеся запросы или продолжите их в Desktop; автоматический Resume отключён.')
    resolved = catalog.resolve(command.action_id)
    request = ActionRequest(rid, ChatRef(tid), resolved.snapshot, WAITING, now())
    return store.create_request(request, resolved.binding, c.title)
