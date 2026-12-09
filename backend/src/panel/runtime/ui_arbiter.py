"""FIFO arbitration of the Desktop window shared by all chats."""
from collections import deque
from contextlib import ExitStack, contextmanager
import fcntl
import threading
import time

from panel.modules.shared.interrupts import RuntimeStopping
from panel.runtime.ports import UIActivity, UIStatus


class DesktopUIArbiter:
    def __init__(self, directory, on_status=None):
        self.directory = directory
        self.condition = threading.Condition()
        self.waiters = deque()
        self.owner = False
        self.stopping = False
        self.activity = None
        self.waiting_for_host_lock = False
        self.on_status = on_status
        self.publish_status()

    def publish_status(self):
        if self.on_status is not None:
            self.on_status(UIStatus(self.activity, len(self.waiters), self.waiting_for_host_lock,
                                    self.stopping, time.time()))

    def _wait(self, deadline, interval=None):
        if self.stopping:
            raise RuntimeStopping('Панель завершает работу')
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise TimeoutError('Desktop занят другой операцией. Повторите отмену.')
        if interval is not None:
            remaining = interval if remaining is None else min(remaining, interval)
        self.condition.wait(remaining)

    @contextmanager
    def acquire(self, *, wait=True, timeout=None, activity=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        ticket = object()
        with self.condition:
            if self.stopping:
                raise RuntimeStopping('Панель завершает работу')
            if not wait and (self.owner or self.waiters):
                raise BlockingIOError('Переключаем настройки Desktop. Повторите через несколько секунд.')
            self.waiters.append(ticket)
            self.publish_status()
            self.condition.notify_all()
            try:
                while self.owner or self.waiters[0] is not ticket:
                    self._wait(deadline)
                if self.stopping:
                    raise RuntimeStopping('Панель завершает работу')
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('Desktop занят другой операцией. Повторите отмену.')
                self.owner = True
                self.activity = activity or UIActivity('desktop')
                self.waiting_for_host_lock = True
            finally:
                self.waiters.remove(ticket)
                self.publish_status()
                self.condition.notify_all()
        try:
            # Use the same lock order as legacy processes and diagnostic scripts.
            with ExitStack() as locks:
                for name in ('ui-cycle.lock', 'ui-navigation.lock'):
                    handle = locks.enter_context((self.directory / name).open('a'))
                    while True:
                        with self.condition:
                            if self.stopping:
                                raise RuntimeStopping('Панель завершает работу')
                            if deadline is not None and time.monotonic() >= deadline:
                                raise TimeoutError('Desktop занят другой операцией. Повторите отмену.')
                            try:
                                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                break
                            except BlockingIOError:
                                if not wait:
                                    raise
                                self._wait(deadline, .1)
                with self.condition:
                    self.waiting_for_host_lock = False
                    self.publish_status()
                yield
        finally:
            with self.condition:
                self.owner = False
                self.activity = None
                self.waiting_for_host_lock = False
                self.publish_status()
                self.condition.notify_all()

    def stop_admitting(self):
        with self.condition:
            self.stopping = True
            self.publish_status()
            self.condition.notify_all()

    def wait_idle(self):
        with self.condition:
            while self.owner:
                self.condition.wait()
