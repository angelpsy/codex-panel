"""Bounded executors for blocking operations of one panel runtime."""
from concurrent.futures import ThreadPoolExecutor
import logging
import threading

from panel.modules.shared.interrupts import RuntimeStopping

LOGGER = logging.getLogger(__name__)


class DesktopTasks:
    def __init__(self, *, queue_slots=4, cancellation_slots=2):
        self.lock = threading.Lock()
        self.stopping = False
        self.active = {}
        self.queue = ThreadPoolExecutor(max_workers=queue_slots, thread_name_prefix='panel-queue')
        self.cancellation = ThreadPoolExecutor(max_workers=cancellation_slots,
                                               thread_name_prefix='panel-cancel')

    def busy(self, kind, key):
        with self.lock:
            return (kind, key) in self.active

    def submit(self, kind, key, task, *args):
        identifier = (kind, key)
        pool = self.queue if kind == 'queue' else self.cancellation
        with self.lock:
            if self.stopping:
                raise RuntimeStopping('Панель завершает работу')
            if identifier in self.active:
                return False
            future = pool.submit(task, *args)
            self.active[identifier] = future
        future.add_done_callback(lambda done: self._finished(identifier, done))
        return True

    def _finished(self, identifier, future):
        with self.lock:
            if self.active.get(identifier) is future:
                del self.active[identifier]
        if not future.cancelled() and future.exception() is not None:
            error = future.exception()
            LOGGER.error('Task failed for %s %s', *identifier,
                         exc_info=(type(error), error, error.__traceback__))

    def stop_admitting(self):
        with self.lock:
            self.stopping = True

    def join(self):
        self.queue.shutdown(wait=True, cancel_futures=True)
        self.cancellation.shutdown(wait=True, cancel_futures=True)
