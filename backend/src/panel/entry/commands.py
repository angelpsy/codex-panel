"""Public command facade: dispatch to the owning module, without its policies."""
from dataclasses import dataclass
from panel.modules.chats.application import ChatCommands
from panel.modules.execution.application.execution import ExecutionCommands, SubmitAction


@dataclass
class Commands:
    execution: ExecutionCommands
    chats: ChatCommands

    def submit(self, command: SubmitAction): return self.execution.submit(command)
    def mode(self, thread, mode): return self.execution.mode(thread, mode)
    def open(self, thread): return self.chats.open(thread)
    def cancel(self, request, thread, kind): return self.execution.cancel(request, thread, kind)
    def recheck(self, request, thread): return self.execution.recheck(request, thread)
    def pin(self, thread, pinned): return self.chats.pin(thread, pinned)
    def manage(self, thread, clear=False): return self.execution.manage(thread, clear)
    def unpause(self, thread): return self.execution.unpause(thread)
