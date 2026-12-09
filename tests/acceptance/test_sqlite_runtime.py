from contextlib import nullcontext
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from panel.adapters.outbound.desktop import DesktopError
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.bootstrap.container import build_application
from panel.bootstrap.settings import ROOT, Settings
from panel.modules.execution.domain.state import WAITING
from panel.modules.execution.domain.execution import RestorationIntent, SessionPhase
from fixtures.sqlite_desktop import FakeDesktop
from fixtures import infrastructure as services
from panel.adapters.outbound.pairing import Credentials

THREAD = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
RUN = '33333333-3333-4333-8333-333333333333'
STOP = '44444444-4444-4444-8444-444444444444'
DELETE = '55555555-5555-4555-8555-555555555555'
UNCERTAIN = '66666666-6666-4666-8666-666666666666'
FIXTURE = ROOT / 'tests/fixtures/sqlite_desktop.py'


class SQLiteFixture(unittest.TestCase):
    desktop_type = FakeDesktop

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / '.local'
        self.data.mkdir()
        self.home = self.root / 'desktop'
        self.home.mkdir()
        self.db = self.root / 'panel.sqlite'
        source = os.environ.get('PANEL_TEST_SQLITE_COPY')
        if source:
            shutil.copyfile(source, self.db)
            self.db.chmod(0o600)
        else:
            SQLiteStore(self.db).initialize()
        self.store = SQLiteStore(self.db)
        shutil.copytree(ROOT / 'config', self.root / 'config')
        self.cli = self.root / 'fake-codex'
        args = [sys.executable, '-B', str(FIXTURE), '--fake-queue', str(self.home)]
        self.cli.write_text('#!/bin/sh\nexec ' + ' '.join(map(shlex.quote, args)) + ' "$@"\n')
        self.cli.chmod(0o700)
        for name, schema in [
            ('state_5.sqlite', '''
                CREATE TABLE threads(id, name, model, reasoning_effort, archived, source,
                                     thread_source, recency_at_ms, recency_at, updated_at);
            '''),
            ('thread_history_1.sqlite', '''
                CREATE TABLE thread_turns(thread_id, turn_id, status, rollout_ordinal);
                CREATE TABLE thread_items(thread_id, turn_id, item_json, rollout_ordinal);
            '''),
            ('queue_1.sqlite', 'CREATE TABLE queued_items(id, thread_id)'),
        ]:
            with sqlite3.connect(self.home / name) as conn:
                conn.executescript(schema)
        with sqlite3.connect(self.home / 'state_5.sqlite') as conn:
            conn.execute("INSERT INTO threads VALUES (?, 'Fixture', 'gpt-6-astra', 'medium', "
                         "0, 'vscode', 'user', 1, 1, 1)", (THREAD,))
        settings = replace(Settings.local(), root=self.root, data=self.data, codex_home=self.home,
                           database=self.db, cli=str(self.cli))
        self.settings = settings
        self.app = build_application(settings)
        self.app.credentials.initialize()
        from panel.bootstrap import container, local_services
        for module in (container, local_services):
            replacement = patch.object(module, 'DesktopClient', self.desktop_type)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.addCleanup(self.close_runtime)

    def close_runtime(self):
        self.app.runtime.stop_admitting()
        self.app.runtime.join()

    def until(self, condition, timeout=7):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = condition()
            if result:
                return result
            time.sleep(.02)
        self.fail('Timed out waiting for fixture state')

    def http(self, path, body=None, *, cookie=None):
        handler = object.__new__(self.app.handler)
        handler.path = path
        handler.reply = Mock()
        raw = json.dumps(body).encode()
        handler.headers = {'Content-Length': str(len(raw))}
        if cookie is None:
            handler.headers['Authorization'] = 'Bearer ' + self.app.credentials.value
        else:
            handler.headers['Cookie'] = cookie
        handler.rfile = io.BytesIO(raw)
        (handler.do_GET if body is None else handler.do_POST)()
        return handler.reply.call_args.args

    def body(self, rid, **extra):
        return dict(threadId=THREAD, requestId=rid, **extra)

    def run_worker(self):
        self.until(lambda: not self.app.runtime.executor_busy(THREAD))

    def native_request(self, rid, *, running):
        prompt = f'[CP:{rid}]\nfixture'
        request = dict(requestId=rid, threadId=THREAD, chatTitle='Fixture', actionId='review-quality',
                       status=WAITING, prompt=prompt)
        journal = dict(requestId=rid, threadId=THREAD, phase='enqueueing', prompt=prompt, afterOrdinal=1,
                       cancelMarker=f'[CP:{rid}]')
        with self.store.transaction() as tx:
            tx.admit(request)
            tx.prepare_delivery(rid, 0, journal)
            tx.record_delivery(rid, 1, dict(journal, phase='desktop_queued', queueId='queued'))
        if running:
            event = json.dumps({'type': 'userMessage', 'content': [{'type': 'text', 'text': prompt}]})
            with sqlite3.connect(self.home / 'thread_history_1.sqlite') as conn:
                conn.execute('INSERT INTO thread_items VALUES (?,?,?,2)', (THREAD, 'running', event))
                conn.execute("INSERT INTO thread_turns VALUES (?, 'running', 'inProgress', 2)", (THREAD,))
        else:
            with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
                conn.execute("INSERT INTO queued_items VALUES ('queued', ?)", (THREAD,))

    def cancel(self, key, kind):
        status, response = self.http('/api/cancel', self.body(key, kind=kind))
        self.assertEqual(status, 202, response)
        self.wait_for_cancel(key, 'deleted' if kind == 'delete' else 'stopped')

    def wait_for_cancel(self, key, expected):
        def settled():
            self.app.runtime.schedule_due_sessions()
            return self.app.runtime.work.records.cancellation(key)['status'] == expected
        self.until(settled)


class SQLiteRuntimeTests(SQLiteFixture):
    def test_submit_restore_cancel_and_recover(self):
        # Existing session verifiers coexist with newly issued sessions on the copied store.
        token = 'fixture-browser-token'
        with self.store.transaction() as tx:
            state = tx.metadata('pairing') or {'sessions': {}}
            state['sessions'][Credentials.digest(token)] = time.time() + 60
            tx.save_metadata('pairing', state)
        status, state = self.http('/api/state', cookie='__Host-panel-session=' + token)
        self.assertEqual((status, state['apiVersion']), (200, 3))
        body = self.body(RUN, actionId='review-quality')
        self.assertEqual(self.http('/api/run', body)[0], 202)
        self.assertEqual(self.http('/api/run', body)[0], 200)
        self.run_worker()
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(RUN)['status'], 'completed')
            self.assertEqual(tx.delivery(RUN)['restoreTarget'], ['gpt-6-astra', 'medium'])
            self.assertEqual(tx.work_keys(), [])
        self.assertEqual(self.http('/api/request/' + RUN)[0], 200)

        self.native_request(DELETE, running=False)
        self.cancel(DELETE, 'delete')
        self.native_request(STOP, running=True)
        with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
            conn.execute("INSERT INTO queued_items VALUES ('keep', ?)", (THREAD,))
        self.cancel(STOP, 'stop')
        with self.store.snapshot() as tx:
            self.assertEqual(tx.cancellation(DELETE)['status'], 'deleted')
            self.assertEqual(tx.cancellation(STOP)['status'], 'stopped')
            self.assertIsNotNone(tx.chat(THREAD, 'paused'))
            self.assertIsNone(tx.chat(THREAD, 'cancel'))
        with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
            self.assertEqual(conn.execute('SELECT id FROM queued_items').fetchall(), [('keep',)])
        before = (self.home / 'ui-effects').read_text().splitlines()
        self.assertEqual(before[-2:], ['delete_queue', 'stop_turn'])

        with self.store.transaction() as tx:
            # Separate chat reaches prepared and then loses the worker before a receipt.
            tx.admit(dict(requestId=UNCERTAIN, threadId='unresolved', actionId='review',
                          status=WAITING, prompt='test'))
            tx.prepare_delivery(UNCERTAIN, 0, dict(requestId=UNCERTAIN, threadId='unresolved',
                phase='enqueueing', prompt='exact', afterOrdinal=0))
        with patch.object(self.app.runtime, 'readiness', return_value=True):
            self.app.runtime.recovery_tick()
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(UNCERTAIN)['status'], 'needs_attention')
            self.assertEqual(tx.work_keys(), [])
        self.assertEqual((self.home / 'ui-effects').read_text().splitlines(), before)
        self.assertEqual(list(self.data.rglob('*.json')), [])

    def restart_after_worker_loss(self, where, exit_code, phase):
        body = self.body(RUN, actionId='review-quality')
        result = subprocess.run(
            [sys.executable, '-B', str(FIXTURE), '--crash-runtime', where, str(self.root),
             str(self.data), str(self.home), self.settings.cli, str(self.db), THREAD, RUN],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, exit_code, (result.stdout, result.stderr))
        with self.store.snapshot() as tx:
            self.assertEqual(tx.delivery(RUN)['phase'], phase)
            self.assertIsNotNone(tx.active_session(THREAD))
            self.assertEqual(tx.work_keys(), [])

        self.close_runtime()
        self.app = build_application(self.settings)
        self.app.credentials.initialize()
        reported_crash = self.assertLogs(services.LOGGER, level='ERROR') if where == 'after-send' else nullcontext()
        with patch.object(self.app.runtime, 'readiness', return_value=True), reported_crash:
            self.app.runtime.recovery_tick()
            self.app.runtime.schedule_due_sessions()
            self.run_worker()
            self.app.runtime.schedule_due_sessions()
        self.assertEqual(self.http('/api/run', body)[0], 200)
        with sqlite3.connect(self.home / 'thread_history_1.sqlite') as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM thread_items').fetchone()[0], 1)
        with self.store.snapshot() as tx:
            self.assertIsNone(tx.active_session(THREAD))
            return tx.delivery(RUN)

    def test_recovery_advances_past_focus_failure_before_delivery(self):
        runtime = self.app.runtime
        first = self.body(RUN, actionId='review-quality')
        second = self.body(DELETE, actionId='review-behavior')
        with patch.object(runtime, 'schedule', return_value=False):
            self.assertEqual(self.http('/api/run', first)[0], 202)
            self.assertEqual(self.http('/api/run', second)[0], 202)

        with patch.object(FakeDesktop, 'preset', side_effect=DesktopError('Codex did not become frontmost')), \
             self.assertLogs('panel.runtime.services', level='ERROR'):
            self.assertTrue(runtime.schedule(THREAD))
            self.run_worker()

        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(RUN)['status'], 'needs_attention')
            self.assertIsNone(tx.delivery(RUN))
            self.assertEqual(tx.request(DELETE)['status'], WAITING)
        self.assertEqual(self.http('/api/run', first)[0], 200)

        with patch.object(runtime, 'readiness', return_value=True):
            runtime.recovery_tick()
            self.run_worker()

        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(RUN)['status'], 'needs_attention')
            self.assertIsNone(tx.delivery(RUN))
            self.assertEqual(tx.request(DELETE)['status'], 'completed')
        with sqlite3.connect(self.home / 'thread_history_1.sqlite') as conn:
            messages = conn.execute('SELECT item_json FROM thread_items').fetchall()
        self.assertEqual(len(messages), 1)
        self.assertIn(f'[CP:{DELETE}]', messages[0][0])

    def test_process_loss_after_cli_accepts_does_not_resend(self):
        journal = self.restart_after_worker_loss('after-send', 71, 'enqueueing')
        self.assertEqual(journal['phase'], 'needs_attention')
        self.assertEqual(journal['stoppedAtPhase'], 'enqueueing')
        self.assertEqual(self.http('/api/run', self.body(DELETE, actionId='review-behavior'))[0], 202)
        self.run_worker()
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(DELETE)['status'], WAITING)
            self.assertIsNone(tx.delivery(DELETE))

    def test_process_loss_after_receipt_continues_observation_and_restores(self):
        journal = self.restart_after_worker_loss('after-receipt', 72, 'desktop_queued')
        self.assertEqual(journal['phase'], 'completed')
        self.assertEqual(journal['restoreTarget'], ['gpt-6-astra', 'medium'])

    def test_due_session_is_scheduled_even_when_all_requests_are_terminal(self):
        from panel.adapters.outbound.sqlite_runtime import SQLiteStepStore
        from panel.modules.execution.application.queue_steps import QueueSession

        self.native_request(RUN, running=True)
        with self.store.transaction() as tx:
            journal = dict(tx.delivery(RUN), phase='completed_group', turnStatus='completed')
            tx.record_delivery(RUN, tx.request_revision(RUN), journal)
        with sqlite3.connect(self.home / 'thread_history_1.sqlite') as conn:
            conn.execute("UPDATE thread_turns SET status='completed' WHERE turn_id='running'")
        store = SQLiteStepStore(self.app.runtime.work.records, THREAD)
        store.commit(QueueSession(RUN, None, phase=SessionPhase.RESTORING, completed=(RUN,),
                                   profile_intent=RestorationIntent.for_preference(None)))
        self.assertEqual(store.pending(), [])

        with patch.object(self.app.runtime, 'readiness', return_value=True):
            self.app.runtime.schedule_due_sessions()
            self.run_worker()
        with self.store.snapshot() as tx:
            self.assertEqual(tx.request(RUN)['status'], 'completed')
            self.assertIsNone(tx.active_session(THREAD))
        self.assertFalse((self.home / 'ui-effects').exists())


class SQLiteUnifiedRuntimeTests(SQLiteFixture):
    """Real SQLite and guard entry point with deterministic Desktop fixtures."""

    other = 'aaaaaaaa-bbbb-4ccc-8ddd-111111111111'
    other_request = '77777777-7777-4777-8777-777777777777'

    class desktop_type(FakeDesktop):
        def preset(self, name, values=None):
            if name != 'resume_queue':
                return super().preset(name, values)

    def setUp(self):
        super().setUp()
        with sqlite3.connect(self.home / 'state_5.sqlite') as conn:
            conn.execute("INSERT INTO threads VALUES (?, 'Other fixture', 'gpt-6-astra', 'medium', "
                         "0, 'vscode', 'user', 1, 1, 1)", (self.other,))

    def native_finish(self, thread, prompt):
        with sqlite3.connect(self.home / 'thread_history_1.sqlite') as db:
            ordinal = db.execute('SELECT COALESCE(MAX(rollout_ordinal),0)+1 FROM thread_items').fetchone()[0]
            event = json.dumps({'type': 'userMessage', 'content': [{'type': 'text', 'text': prompt}]})
            db.execute('INSERT INTO thread_items VALUES (?,?,?,?)', (thread, 'fixture-turn', event, ordinal))
            db.execute('INSERT INTO thread_turns VALUES (?,?,?,?)', (thread, 'fixture-turn', 'completed', ordinal))

    def request_status(self, key):
        with self.store.snapshot() as tx:
            return tx.request(key)['status']

    def test_other_chat_completes_while_first_waits_and_ui_commands_remain_nonblocking(self):
        from panel.adapters.outbound.queue import CliDelivery
        from panel.modules.execution.application.execution_ports import DeliveryConfirmed
        from panel.adapters.outbound.recovery_files import available

        def deliver(_self, thread, envelope):
            if thread == THREAD:
                with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
                    conn.execute('INSERT INTO queued_items VALUES (?,?)', ('queued', thread))
            else:
                self.native_finish(thread, envelope.prompt)
            return DeliveryConfirmed('queued')

        runtime = self.app.runtime
        submit = runtime.executor.tasks.submit

        def check_handoff(kind, key, task, *args):
            if kind == 'queue':
                with available(self.app.settings.data / f'thread-{key}.lock') as free:
                    self.assertTrue(free, 'The scheduler must release its thread lease before dispatch')
            return submit(kind, key, task, *args)

        with patch.object(CliDelivery, 'send', deliver), patch.object(subprocess, 'Popen') as spawn, \
             patch.object(runtime.executor.tasks, 'submit', side_effect=check_handoff):
            self.assertEqual(self.http('/api/run', self.body(RUN, actionId='review-quality'))[0], 202)
            self.until(lambda: not runtime.executor_busy(THREAD) and
                       runtime.work.records.active_session(THREAD)['not_before'] > time.time())
            with runtime.executor.ui.acquire():
                self.assertEqual(self.http('/api/mode', {'threadId':self.other, 'mode':'light'})[0], 409)
                self.assertEqual(self.http('/api/open', {'threadId':self.other})[0], 409)
                self.assertEqual(self.http('/api/pin', {'threadId':self.other, 'pinned':True})[0], 200)
            body = dict(threadId=self.other, requestId=self.other_request, actionId='review-quality')
            self.assertEqual(self.http('/api/run', body)[0], 202)
            self.until(lambda: self.request_status(self.other_request) == 'completed')
            self.assertEqual(self.request_status(RUN), 'desktop_queued')
            self.assertTrue(runtime.worker_active(THREAD))
            with self.store.snapshot() as tx:
                self.native_finish(THREAD, tx.delivery(RUN)['prompt'])
            with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
                conn.execute('DELETE FROM queued_items')
            with patch.object(runtime, 'readiness', return_value=True):
                def settled():
                    runtime.schedule_due_sessions()
                    return self.request_status(RUN) == 'completed'
                self.until(settled)
            spawn.assert_not_called()

    def test_cancel_releases_ui_before_db_confirmation_and_stop_keeps_pause(self):
        runtime = self.app.runtime
        self.native_request(DELETE, running=False)
        with runtime.executor.ui.acquire():
            self.assertEqual(self.http('/api/cancel', self.body(DELETE, kind='delete'))[0], 202)
            operation = runtime.work.records.cancellation(DELETE)
            self.assertEqual(operation['status'], 'requested')
            self.assertIsNotNone(runtime.work.records.chat(THREAD, 'cancel'))
        # Wait for the real guard and the stubbed Desktop Delete. Confirmation still
        # needs three seconds of absence, but other chat commands can acquire UI.
        def deleted_in_desktop():
            with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
                return not conn.execute('SELECT * FROM queued_items').fetchall()
        self.until(deleted_in_desktop)
        self.until(lambda: not runtime.executor.ui.owner)
        self.assertEqual(runtime.work.records.cancellation(DELETE)['status'], 'working')
        with runtime.executor.ui.acquire(wait=False):
            self.assertIsNotNone(runtime.work.records.chat(THREAD, 'cancel'))
        self.wait_for_cancel(DELETE, 'deleted')

        self.native_request(STOP, running=True)
        with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
            conn.execute("INSERT INTO queued_items VALUES ('keep', ?)", (THREAD,))
        self.assertEqual(self.http('/api/cancel', self.body(STOP, kind='stop'))[0], 202)
        self.wait_for_cancel(STOP, 'stopped')
        self.assertTrue(runtime.work.records.paused(THREAD))
        self.assertIsNone(runtime.work.records.chat(THREAD, 'cancel'))
        with sqlite3.connect(self.home / 'queue_1.sqlite') as conn:
            self.assertEqual(conn.execute('SELECT id FROM queued_items').fetchall(), [('keep',)])
        self.assertEqual((self.home / 'ui-effects').read_text().splitlines(), ['delete_queue', 'stop_turn'])

    def test_restart_continues_acknowledged_delete_without_another_click(self):
        self.native_request(DELETE, running=False)
        self.assertEqual(self.http('/api/cancel', self.body(DELETE, kind='delete'))[0], 202)
        self.until(lambda: bool(self.app.runtime.work.records.chat(THREAD, 'cancel-confirmation')))
        self.close_runtime()

        self.app = build_application(self.settings)
        self.app.credentials.initialize()
        self.wait_for_cancel(DELETE, 'deleted')
        self.assertEqual((self.home / 'ui-effects').read_text().splitlines(), ['delete_queue'])
        self.assertIsNone(self.app.runtime.work.records.chat(THREAD, 'cancel-confirmation'))

    def test_restart_before_ack_does_not_click_stop_again(self):
        self.native_request(STOP, running=True)
        old = time.time() - 31
        operation = dict(requestId=STOP, operationId='lost-ack', threadId=THREAD, kind='stop',
                         expected={'kind': 'running', 'turnId': 'running'}, status='requested', createdAt=old)
        with self.store.transaction() as tx:
            tx.begin_cancellation(operation)
            tx.prepare_cancellation(dict(operation, status='working', expiresAt=old + 18),
                                    {'threadId': THREAD, 'reason': 'Stop prepared'})
        self.app.runtime.recovery_tick()
        self.assertEqual(self.app.runtime.work.records.cancellation(STOP)['status'], 'failed')
        self.assertTrue(self.app.runtime.work.records.paused(THREAD))
        self.assertFalse((self.home / 'ui-effects').exists())

    def test_shutdown_drains_inflight_delivery_and_restart_does_not_resend(self):
        from panel.adapters.outbound.queue import CliDelivery
        from panel.modules.execution.application.execution_ports import DeliveryConfirmed
        import threading
        from concurrent.futures import ThreadPoolExecutor

        entered, release = threading.Event(), threading.Event()
        calls = []

        def deliver(_self, thread, envelope):
            calls.append(thread)
            entered.set()
            if not release.wait(5):
                raise TimeoutError('Fixture did not release CLI')
            self.native_finish(thread, envelope.prompt)
            return DeliveryConfirmed('queued')

        runtime = self.app.runtime
        with patch.object(CliDelivery, 'send', deliver), ThreadPoolExecutor(max_workers=1) as pool:
            try:
                self.assertEqual(self.http('/api/run', self.body(RUN, actionId='review-quality'))[0], 202)
                self.assertTrue(entered.wait(4))
                with self.store.snapshot() as tx:
                    self.assertEqual(tx.delivery(RUN)['phase'], 'enqueueing')
                runtime.stop_admitting()
                drained = pool.submit(runtime.join)
                self.assertFalse(drained.done())
            finally:
                release.set()
            drained.result(timeout=5)
            with self.store.snapshot() as tx:
                self.assertEqual(tx.delivery(RUN)['phase'], 'desktop_queued')
                self.assertIsNotNone(tx.active_session(THREAD))
            self.app = build_application(self.settings)
            runtime = self.app.runtime
            with patch.object(runtime, 'readiness', return_value=True):
                runtime.recovery_tick()
                runtime.schedule_due_sessions()
                self.until(lambda: self.request_status(RUN) == 'completed')
            self.assertEqual(calls, [THREAD])
            with self.store.snapshot() as tx:
                self.assertEqual(tx.delivery(RUN)['restoreTarget'], ['gpt-6-astra', 'medium'])
                self.assertIsNone(tx.active_session(THREAD))
