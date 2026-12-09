"""Recover interrupted operations without repeating external effects."""
from dataclasses import dataclass, replace
from typing import Optional

from panel.modules.execution.domain.state import ACTIVE_CANCEL, ATTENTION, OUTCOME_UNKNOWN, TERMINAL, WAITING
from panel.modules.shared.clock import Clock
from panel.modules.execution.application.execution_ports import RecoveryRepository


@dataclass(frozen=True)
class RepairResult:
    request_id: str
    error: Optional[str] = None


def repair(store: RecoveryRepository, clock: Clock, managed=None, confirming=None):
    repaired = []
    for key in store.requests():
        try:
            thread = store.recovery_state(key).thread
            with store.thread_available(thread) as thread_free, store.worker_available(key) as worker_free:
                if not thread_free or not worker_free:
                    continue
                if (managed is None or not managed(thread)) and repair_delivery(key, store):
                    repaired.append(RepairResult(key))

            op = store.cancel_operation(key)
            if op is None or op.status not in ACTIVE_CANCEL or clock.time() - (op.created_at or 0) < 30:
                continue
            with store.cancellation_available(thread) as free:
                if not free:
                    continue
                op = store.cancel_operation(key)
                if op is None or op.status not in ACTIVE_CANCEL or clock.time() - (op.created_at or 0) < 30:
                    continue
                if confirming is not None and confirming(thread, op):
                    continue
                error = 'Процесс отмены завершился. Проверьте состояние запроса; повторного нажатия не было.'
                store.abandon_cancellation(replace(op, status='failed', error=error, finished_at=clock.time()))
        except (OSError, ValueError, KeyError) as error:
            # A damaged individual journal must not hide all chats.
            repaired.append(RepairResult(key, str(error)))
    return repaired


def repair_delivery(key, store):
    state = store.recovery_state(key)
    journal = store.evidence(key)
    if journal is not None:
        if journal.phase not in TERMINAL | {ATTENTION, OUTCOME_UNKNOWN}:
            stopped = replace(journal, stopped_at_phase=journal.phase, phase=ATTENTION,
                              error='Обработчик завершился. Проверяем запрос в Desktop; повторной отправки нет.')
            store.save_evidence(state, stopped)
            return True
        if journal.phase == ATTENTION and state.status != ATTENTION:
            store.write_recovery(replace(state, status=ATTENTION, error=journal.error))
            return True
    elif state.status not in TERMINAL | {WAITING, ATTENTION, OUTCOME_UNKNOWN}:
        store.write_recovery(replace(state, status=ATTENTION,
                                     error='Нет журнала доставки. Автоматическая отправка запрещена.'))
        return True
    return False
