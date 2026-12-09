"""Cancellation confirmation, independent of UI protocol and storage.

The adapter holds cancellation and UI leases. Pause is durable before Stop;
unknown outcomes are never retried or resumed here.
"""
from dataclasses import replace

from panel.modules.execution.domain.state import ACTIVE_CANCEL
from panel.modules.execution.domain.cancellation import CancellationOperation
from panel.modules.shared.clock import Clock
from panel.modules.execution.application.execution_ports import CancellationExecution, CancellationRepository
from panel.modules.execution.application.storage import CancellationConfirmation
from panel.modules.shared.errors import RequestConflict


def press(operation: CancellationOperation, effects: CancellationExecution, clock: Clock):
    if effects.locate() != operation.expected:
        raise ValueError('Запрос изменил состояние. Обновите панель и выберите действие снова.')
    effects.open_chat()
    if effects.locate() != operation.expected:
        raise ValueError('Запрос изменил состояние при открытии чата. Нажатий не было.')
    title = effects.title()
    # Persist before Stop: even an uncertain ACK must never
    # allow an automatic Resume, including after a restart.
    prepared = replace(operation, status='working', ui_title=title, expires_at=clock.time()+18)
    effects.prepare(prepared, prepared.requires_pause)
    effects.press(prepared)
    return prepared

def observe_confirmation(op, effects, progress, now):
    """Choose a result from one observation. Only the caller can issue a UI effect."""
    if now >= progress.deadline:
        raise TimeoutError('Нет подтверждения отмены в Desktop. Автоматического повтора нет.')
    live = effects.locate()
    absent_since = progress.absent_since
    if op.kind == 'delete':
        if live.kind == 'absent':
            if absent_since is None:
                absent_since = now
            if now - absent_since >= 3:
                return 'deleted', progress
        elif live.kind in ('running', 'finished'):
            raise ValueError('Запрос успел начать выполнение. Он не отмечен удалённым; обновите панель.')
        else:
            absent_since = None
    elif live.turn_id == (op.expected.turn_id if op.expected else None) and live.turn_status == 'interrupted':
        return 'stopped', progress
    elif live.kind == 'finished':
        raise ValueError('Запрос завершился до подтверждения остановки')
    return None, replace(progress, not_before=now + .25, absent_since=absent_since)


def advance_cancellation(op: CancellationOperation, effects: CancellationExecution,
                         records: CancellationRepository, clock: Clock, navigation):
    """Run one prepared effect or one confirmation read in a SQLite worker."""
    thread = op.thread
    progress = records.confirmation(thread, op.operation_id)
    if op.status == 'requested':
        with navigation():
            op = press(op, effects, clock)
            # A crash before this commit leaves a working operation with no
            # proof of acknowledgement. Recovery must not press again.
            now = clock.time()
            progress = CancellationConfirmation(op.request_id, op.operation_id, now + 15, now)
            records.save_confirmation(thread, progress)
    elif progress is None:
        return

    now = clock.time()
    if now < progress.not_before:
        return
    result, progress = observe_confirmation(op, effects, progress, now)
    if result is None:
        records.save_confirmation(thread, progress)
    else:
        effects.save(replace(op, status=result, finished_at=clock.time(), error=None))


class CancelConflict(RequestConflict):
    """Cancellation no longer matches the request or its current state."""


def submit(rid, tid, kind, records: CancellationRepository, availability, locate, start, now, new_id, report_failure):
    if records.thread(rid) != tid or kind not in ('delete', 'stop'):
        raise CancelConflict('Неверный запрос отмены')
    with records.lease(tid):
        old = records.load_operation(rid)
        if old and old.status in ACTIVE_CANCEL + ('deleted', 'stopped'):
            return old
        available = availability(rid)
        if available.kind != kind:
            raise CancelConflict(available.reason or 'Состояние запроса изменилось. Обновите панель.')
        barrier = records.barrier(tid)
        if barrier is not None and barrier.request_id != rid:
            raise CancelConflict('В этом чате уже обрабатывается отмена')
        expected = locate(rid)
        op = CancellationOperation(operation_id=new_id(), status='requested', request_id=rid,
                                   thread=tid, kind=kind, expected=expected, created_at=now())
        records.begin(op)
        try:
            start(rid)
        except Exception as error:
            report_failure(rid)
            records.finish(replace(op, status='failed', error=str(error)))
            raise
        return op


def guard(rid, operation_id, identity, op, locate, unique_title, now):
    if op.operation_id != operation_id or op.status != 'working' or now() > (op.expires_at or 0):
        raise ValueError('Команда отмены устарела')
    if identity not in ('marker', 'unique_title'):
        raise ValueError('Неизвестный способ проверки чата')
    if identity == 'unique_title':
        if op.kind != 'stop' or not op.ui_title:
            raise ValueError('Нет подтверждения выбранного чата')
        if not unique_title(op.thread, op.ui_title):
            raise ValueError('Заголовок чата не уникален или изменился. Откройте нужный запрос в Desktop.')
    if locate(rid) != op.expected:
        raise ValueError('Запрос уже изменил состояние; нажатие отменено')
    return True
