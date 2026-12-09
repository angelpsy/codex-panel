"""Transport-independent entry points for panel commands.

A transport validates and maps its envelope. Commands own admission/scheduling
order; UI operations never acquire the global admission lock.
"""
from dataclasses import dataclass
from typing import Callable, ContextManager
from panel.modules.chats.application import ChatView
from panel.modules.actions.application import ActionCatalog
from panel.modules.execution.application.execution_ports import (RequestAdmission, ProfileControls, Scheduling, RequestCancellation, QueueAdministration)
from panel.modules.shared.errors import InvalidRequest
from panel.modules.execution.application.queue_commands import manage_pending, release_pause
from panel.modules.execution.application.submit import SubmitAction, accept_action


@dataclass
class ExecutionCommands:
    admission: RequestAdmission
    catalog: ActionCatalog
    chats: Callable[[str], ChatView]
    controls: ProfileControls
    scheduling: Scheduling
    queue: QueueAdministration
    cancellation: RequestCancellation
    lock: ContextManager
    now: Callable[[], float]
    recheck_outcome: Callable[[str, str], str]

    def submit(self, command: SubmitAction):
        with self.lock:
            created = accept_action(command, self.admission, self.catalog, self.chats, self.now)
            if created:
                self.scheduling.reap()
                self.scheduling.schedule(command.thread_id)
            return created

    def mode(self, thread, mode):
        if not self.controls.valid_mode(mode):
            raise InvalidRequest('Неизвестный режим')
        self.chats(thread)
        self.controls.change_mode(thread, mode)


    def cancel(self, request, thread, kind):
        self.chats(thread)
        with self.lock:
            return self.cancellation.submit(request, thread, kind)


    def recheck(self, request, thread):
        return self.recheck_outcome(request, thread)

    def manage(self, thread, clear=False):
        with self.lock:
            self.chats(thread)
            return manage_pending(thread, clear, self.scheduling, self.queue)

    def unpause(self, thread):
        with self.lock:
            release_pause(thread, self.scheduling, self.queue, self.chats)
