"""Startup/reconnect recovery; never resend a request with a delivery journal."""
from contextlib import contextmanager
import fcntl
import json
import time
from pathlib import Path

TERMINAL={'completed','failed_restored','cancelled','completed_group','failed_group'}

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
            state=json.loads(path.read_text());tid=state['threadId']
            with available(data/('thread-'+tid+'.lock')) as thread_free, available(path.parent/'worker.lock') as worker_free:
                if not thread_free or not worker_free:continue
                jp=path.parent/'ui-cycle.json'
                if jp.exists():
                    journal=json.loads(jp.read_text())
                    if journal.get('phase') not in TERMINAL and journal.get('phase')!='needs_attention':
                        journal.update(stoppedAtPhase=journal.get('phase'),phase='needs_attention',
                            error='Обработчик завершился. Проверяем запрос в Desktop; повторной отправки нет.')
                        atomic(jp,journal)
                        state.update(status='needs_attention',error=journal['error'])
                        atomic(path,state);repaired.append(state.get('requestId'))
                elif state.get('status') not in TERMINAL|{'waiting_for_chat','needs_attention'}:
                    state.update(status='needs_attention',error='Нет журнала доставки. Автоматическая отправка запрещена.')
                    atomic(path,state);repaired.append(state.get('requestId'))
            cp=path.parent/'cancel.json'
            if cp.exists():
                op=json.loads(cp.read_text())
                if op.get('status') not in ('requested','working') or time.time()-op.get('createdAt',0)<30:continue
                with available(data/('cancel-'+tid+'.lock')) as free:
                    if not free:continue
                    op.update(status='failed',error='Процесс отмены завершился. Проверьте состояние запроса; повторного нажатия не было.',finishedAt=time.time())
                    atomic(cp,op)
                    if op.get('kind')=='stop':
                        atomic(data/('thread-'+tid+'-paused.json'),dict(threadId=tid,reason='Неподтверждённая остановка после перезапуска; Resume запрещён'))
                    barrier=data/('thread-'+tid+'-cancel.json')
                    if barrier.exists() and json.loads(barrier.read_text()).get('operationId')==op.get('operationId'):
                        barrier.unlink()
        except (OSError,ValueError,KeyError) as error:
            # A damaged individual journal must not hide all chats.
            repaired.append({'path':str(path),'error':str(error)})
    return repaired
