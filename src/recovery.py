"""Startup/reconnect recovery; never resend a request with a delivery journal."""
from contextlib import contextmanager
import fcntl
import time

from request_state import ACTIVE_CANCEL, ATTENTION, TERMINAL, WAITING, delivery_path, read, save_delivery

@contextmanager
def available(path):
    with path.open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def repair(data, atomic):
    repaired=[]
    for path in data.glob('*/request.json'):
        try:
            state=read(path);tid=state['threadId']
            with available(data/('thread-'+tid+'.lock')) as thread_free, available(path.parent/'worker.lock') as worker_free:
                if not thread_free or not worker_free:continue
                state = read(path)
                jp=delivery_path(path)
                if jp.exists():
                    journal=read(jp)
                    phase = journal.get('phase')
                    if phase not in TERMINAL and phase != ATTENTION:
                        journal.update(stoppedAtPhase=phase, phase=ATTENTION,
                            error='Обработчик завершился. Проверяем запрос в Desktop; повторной отправки нет.')
                        save_delivery(path, state, journal)
                        repaired.append(state.get('requestId'))
                    elif phase == ATTENTION and state.get('status') != ATTENTION:
                        # Recover a crash between writing the journal and its summary.
                        state.update(status=ATTENTION, error=journal.get('error'))
                        atomic(path, state)
                        repaired.append(state.get('requestId'))
                elif state.get('status') not in TERMINAL|{WAITING,ATTENTION}:
                    state.update(status=ATTENTION,error='Нет журнала доставки. Автоматическая отправка запрещена.')
                    atomic(path,state);repaired.append(state.get('requestId'))
            cp=path.parent/'cancel.json'
            if cp.exists():
                op=read(cp)
                if op.get('status') not in ACTIVE_CANCEL or time.time()-op.get('createdAt',0)<30:continue
                with available(data/('cancel-'+tid+'.lock')) as free:
                    if not free:continue
                    op = read(cp)
                    if op.get('status') not in ACTIVE_CANCEL or time.time() - op.get('createdAt', 0) < 30:
                        continue
                    op.update(status='failed',error='Процесс отмены завершился. Проверьте состояние запроса; повторного нажатия не было.',finishedAt=time.time())
                    atomic(cp,op)
                    if op.get('kind')=='stop':
                        atomic(data/('thread-'+tid+'-paused.json'),dict(threadId=tid,reason='Неподтверждённая остановка после перезапуска; Resume запрещён'))
                    barrier=data/('thread-'+tid+'-cancel.json')
                    if barrier.exists() and read(barrier).get('operationId')==op.get('operationId'):
                        barrier.unlink()
        except (OSError,ValueError,KeyError) as error:
            # A damaged individual journal must not hide all chats.
            repaired.append({'path':str(path),'error':str(error)})
    return repaired
