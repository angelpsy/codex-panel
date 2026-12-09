"""Scheduling and lifecycle only; all operations and resources are injected."""
import logging
from typing import Optional

from panel.runtime.ports import QueueWork, SavedWork, WorkLeaseManager, WorkStore

from panel.modules.shared.interrupts import RuntimeStopping

LOGGER = logging.getLogger(__name__)


class PanelRuntime:
    def __init__(self, *, work: WorkStore, queue, leases: WorkLeaseManager, executor, run_queue, repair, reconcile,
                 check_databases, readiness, admission_lock, stop, clock, unavailable_error, poll_cancellations=None):
        self.work, self.queue, self.leases, self.executor = work, queue, leases, executor
        self.run_queue, self.repair, self.reconcile = run_queue, repair, reconcile
        self.check_databases, self.readiness = check_databases, readiness
        self.admission_lock, self.recovery_stop = admission_lock, stop
        self.clock, self.unavailable_error = clock, unavailable_error
        self.poll_cancellations = poll_cancellations

    def stop_admitting(self):
        self.recovery_stop.set()
        self.executor.stop_admitting()

    def join(self):
        self.executor.join()

    def reap_workers(self):
        self.executor.reap()

    def executor_busy(self, thread):
        return self.executor.busy(thread)

    def worker_active(self, thread):
        return self.executor_busy(thread) or bool(self.work.session(thread))

    def schedule(self, thread: str, candidate: Optional[QueueWork] = None):
        if self.recovery_stop.is_set() or self.executor_busy(thread):
            return False
        with self.leases.scheduling(thread) as free:
            if not free:
                return False
            session = self.work.session(thread)
            if session:
                if session.not_before > self.clock.time():
                    return False
                work = session.anchor
            else:
                if self.queue.paused(thread) or self.queue.cancelling(thread):
                    return False
                work = candidate if candidate is not None else self.work.next_pending(thread)
                if work is None or work.thread_id != thread or not self.work.unsent(work.request_id):
                    return False
        # A pool task can run immediately: release the scheduler's lease first.
        return self.launch_worker(work, session)

    def launch_worker(self, work: QueueWork, session: Optional[SavedWork]):
        try:
            self.leases.prepare_worker(work.request_id)
            return self.executor.start(work, self.worker)
        except RuntimeStopping:
            return False
        except OSError:
            if not session:
                self.work.mark_attention(work.request_id, 'Не удалось запустить обработчик. Проверьте журнал на Mac.')
            raise

    def worker(self, work: QueueWork):
        with self.leases.worker(work.request_id) as worker_free:
            if not worker_free:
                return
            with self.leases.scheduling(work.thread_id) as thread_free:
                if not thread_free:
                    return
                try:
                    self.run_queue(work.thread_id, work.request_id)
                except Exception as error:
                    if self.work.session(work.thread_id) is None:
                        self.work.mark_attention(work.request_id, str(error))
                    LOGGER.exception('Desktop queue stopped for request %s', work.request_id)

    def recovery_tick(self):
        with self.admission_lock:
            self.reap_workers()
        self.check_databases()
        self.repair()
        pending = {}
        for candidate in self.work.recovery_candidates():
            work = candidate.work
            if not candidate.observation_only:
                pending.setdefault(work.thread_id, work)
            try:
                if candidate.observation_only or not self.work.session(work.thread_id):
                    self.reconcile(work.request_id)
            except (OSError, ValueError, KeyError):
                LOGGER.exception('Cannot reconcile request %s', work.request_id)
        if not self.readiness():
            return
        with self.admission_lock:
            for thread, work in pending.items():
                try:
                    self.schedule(thread, work)
                except (OSError, ValueError, KeyError):
                    LOGGER.exception('Recovery could not schedule request %s', work.request_id)

    def schedule_due_sessions(self, *, poll_cancellations=True):
        if poll_cancellations:
            self.schedule_due_cancellations()
        candidates = self.work.due(self.clock.time())
        if not candidates or not self.readiness():
            return
        self.check_databases()
        with self.admission_lock:
            self.reap_workers()
            for thread in candidates:
                try:
                    self.schedule(thread)
                except (OSError, ValueError, KeyError):
                    LOGGER.exception('Cannot schedule saved execution session for chat %s', thread)

    def schedule_due_cancellations(self):
        if not self.recovery_stop.is_set() and self.poll_cancellations is not None:
            self.poll_cancellations()

    def recovery_loop(self):
        next_recovery = 0
        while not self.recovery_stop.is_set():
            try:
                self.schedule_due_cancellations()
                now = self.clock.monotonic()
                if now >= next_recovery:
                    next_recovery = now + 5
                    self.recovery_tick()
                self.schedule_due_sessions(poll_cancellations=False)
            except self.unavailable_error:
                pass  # The read model reports the unavailable dependency.
            except Exception:
                LOGGER.exception('Recovery check failed')
            self.recovery_stop.wait(self.executor.poll_interval)
