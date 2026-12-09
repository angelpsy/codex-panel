from concurrent.futures import ThreadPoolExecutor
import fcntl
from pathlib import Path
import tempfile
import threading
import unittest

from panel.modules.shared.interrupts import RuntimeStopping
from panel.runtime.ui_arbiter import DesktopUIArbiter
from panel.runtime.ports import UIActivity


class DesktopUIArbiterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.arbiter = DesktopUIArbiter(self.directory)

    def wait_for_waiters(self, number):
        with self.arbiter.condition:
            self.assertTrue(self.arbiter.condition.wait_for(
                lambda: len(self.arbiter.waiters) == number, timeout=2))

    def test_fifo_and_nonblocking_commands_do_not_overtake_waiters(self):
        order = []

        def access(key):
            with self.arbiter.acquire():
                order.append(key)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.arbiter.acquire():
                first = pool.submit(access, 'first')
                self.wait_for_waiters(1)
                second = pool.submit(access, 'second')
                self.wait_for_waiters(2)
                with self.assertRaises(BlockingIOError):
                    with self.arbiter.acquire(wait=False):
                        self.fail('A second command acquired UI')
                self.assertEqual(order, [])
            first.result(timeout=2)
            second.result(timeout=2)
        self.assertEqual(order, ['first', 'second'])

    def test_ui_status_reports_owner_waiter_and_host_lock(self):
        reports = []
        host_wait = threading.Event()
        entered = threading.Event()
        release = threading.Event()

        def observe(status):
            reports.append(status)
            if status.waiting_for_host_lock:
                host_wait.set()

        self.arbiter = DesktopUIArbiter(self.directory, on_status=observe)
        activity = UIActivity('queue', 'chat', 'request')

        def owner():
            with self.arbiter.acquire(activity=activity):
                entered.set()
                self.assertTrue(release.wait(2))

        def waiter():
            with self.arbiter.acquire():
                pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            with (self.directory / 'ui-navigation.lock').open('a') as legacy:
                fcntl.flock(legacy, fcntl.LOCK_EX)
                holding = pool.submit(owner)
                self.assertTrue(host_wait.wait(2))
                self.assertFalse(entered.is_set())
                self.assertEqual(reports[-1].owner, activity)
            try:
                self.assertTrue(entered.wait(2))
                waiting = pool.submit(waiter)
                self.wait_for_waiters(1)
                self.assertEqual(reports[-1].owner, activity)
                self.assertEqual(reports[-1].waiting, 1)
                self.assertFalse(reports[-1].waiting_for_host_lock)
            finally:
                release.set()
            holding.result(timeout=2)
            waiting.result(timeout=2)
        self.assertIsNone(reports[-1].owner)
        self.assertEqual(reports[-1].waiting, 0)

    def test_legacy_file_lock_is_respected_and_timeout_releases_other_lock(self):
        with (self.directory / 'ui-navigation.lock').open('a') as legacy:
            fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(TimeoutError):
                with self.arbiter.acquire(timeout=.05):
                    self.fail('Legacy UI lock was ignored')
            with (self.directory / 'ui-cycle.lock').open('a') as other:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.arbiter.acquire(wait=False):
            pass

    def test_shutdown_rejects_waiters_and_preserves_active_lease_until_release(self):
        idle = threading.Event()

        def waiter():
            with self.arbiter.acquire():
                self.fail('UI command began during shutdown')

        def join():
            self.arbiter.wait_idle()
            idle.set()

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.arbiter.acquire():
                waiting = pool.submit(waiter)
                self.wait_for_waiters(1)
                self.arbiter.stop_admitting()
                joining = pool.submit(join)
                with self.assertRaises(RuntimeStopping):
                    waiting.result(timeout=2)
                self.assertFalse(idle.is_set())
            joining.result(timeout=2)
        self.assertTrue(idle.is_set())
