"""Explicit queue management. Scheduling only starts and tracks workers."""
from dataclasses import dataclass
from panel.modules.shared.errors import RequestConflict


@dataclass(frozen=True)
class PendingQueueResult:
    started: bool = False
    cancelled: int = 0


def manage_pending(thread, clear, scheduler, repository):
    scheduler.reap()
    if not clear:
        return PendingQueueResult(started=scheduler.schedule(thread))
    with repository.available(thread) as free:
        if not free or scheduler.active(thread):
            raise RequestConflict('Очередь сейчас обрабатывается. Очистка доступна после остановки обработчика.')
        pending = repository.unsent(thread)
        for request_id in pending:
            repository.cancel_unsent(request_id)
        return PendingQueueResult(cancelled=len(pending))


def release_pause(thread, scheduler, repository, chat):
    scheduler.reap()
    if scheduler.active(thread):
        raise BlockingIOError('Дождитесь завершения обработчика очереди')
    with repository.exclusive(thread):
        if chat(thread).busy or repository.cancelling(thread):
            raise RequestConflict('Сначала удалите или завершите оставшиеся запросы Desktop.')
        if repository.has_waiting(thread):
            raise RequestConflict('Сначала очистите ожидающие запросы панели.')
        repository.remove_pause(thread)
