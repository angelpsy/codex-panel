import io
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
from unittest.mock import Mock, patch

from panel.adapters.outbound.admission import FileCatalog
from panel.modules.chats.application import ChatMetadata, ChatView
from panel.modules.access.application import CommandContext, Principal
from panel.adapters.inbound.http_v3 import run_v3
from fixtures.panel_runtime import SQLitePanelTestCase
from panel.runtime.ports import QueueWork
from fixtures import infrastructure as services

THREAD = '11111111-1111-4111-8111-111111111111'
OTHER_THREAD = '22222222-2222-4222-8222-222222222222'


class ServerContractTests(SQLitePanelTestCase):
    def handler(self, path, body=None):
        instance = object.__new__(self.app.handler)
        raw = json.dumps(body).encode()
        instance.path = path
        instance.headers = {'Content-Length': str(len(raw))}
        instance.rfile = io.BytesIO(raw)
        instance.context = lambda **_: CommandContext(Principal.LOCAL_OPERATOR)
        instance.reply = Mock()
        return instance

    def test_release_panel_pause_checks_pending_and_does_not_drive_desktop(self):
        with tempfile.TemporaryDirectory() as directory, \
             self.using_panel(data=Path(directory)), patch.object(self.app.runtime.executor, 'start', return_value=True) as spawn, \
             patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.chats, 'get', return_value=ChatView(ChatMetadata(THREAD, 'Chat'))), \
             patch.object(services.subprocess, 'run') as ui:
            with self.database.transaction() as tx:
                tx.save_chat(THREAD, 'paused', {'reason': 'user stop'})
            self.seed_request('action', threadId=THREAD)

            denied = self.handler('/api/queue/unpause', {'threadId': THREAD})
            denied.do_POST()
            self.assertEqual(denied.reply.call_args.args[0], 409)
            self.assertTrue(self.app.runtime.work.records.paused(THREAD))

            with self.database.transaction() as tx:
                tx.update_request('action', dict(tx.request('action'), status='cancelled'))
            granted = self.handler('/api/queue/unpause', {'threadId': THREAD})
            granted.do_POST()
            granted.reply.assert_called_once_with(200, {'ok': True})
            self.assertFalse(self.app.runtime.work.records.paused(THREAD))
            ui.assert_not_called()
            spawn.assert_not_called()

    def test_concurrent_replay_and_lost_response_keep_one_snapshot(self):
        request_id = '33333333-3333-4333-8333-333333333333'
        body = {'threadId': THREAD, 'requestId': request_id, 'actionId': 'review-quality'}
        barrier = threading.Barrier(2)

        def send(payload):
            request = self.handler('/api/run', payload)
            request.do_POST()
            return request.reply.call_args.args

        def submit():
            barrier.wait(timeout=5)
            return send(body)

        with tempfile.TemporaryDirectory() as directory, \
             self.using_panel(data=Path(directory)), patch.object(self.app.runtime.executor, 'start', return_value=True) as spawn, \
             patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.chats, 'get', return_value=ChatView(ChatMetadata(THREAD, 'Busy chat'), busy=True)):
            with ThreadPoolExecutor(max_workers=2) as executor:
                first, second = executor.submit(submit), executor.submit(submit)
                responses = [first.result(timeout=5), second.result(timeout=5)]
            self.assertEqual(sorted(responses), [
                (200, {'requestId': request_id}), (202, {'requestId': request_id}),
            ])
            snapshot = self.request(request_id)
            with patch.object(FileCatalog, 'actions', side_effect=AssertionError('Replay read the catalog')):
                self.assertEqual(send(body), (200, {'requestId': request_id}))
                self.assertEqual(send(dict(body, threadId=OTHER_THREAD))[0], 409)
            self.assertEqual(self.request(request_id), snapshot)
            with self.database.snapshot() as tx:
                self.assertEqual(tx.request_keys(), [request_id])
            spawn.assert_called_once_with(QueueWork(request_id, THREAD), self.app.runtime.worker)

    def test_waiting_for_desktop_does_not_block_pin_in_another_chat(self):
        entered = threading.Event()
        release = threading.Event()
        pinned = threading.Event()

        def change_mode(*_):
            entered.set()
            release.wait(5)

        mode = self.handler('/api/mode', {'threadId': THREAD, 'mode': 'light'})
        pin = self.handler('/api/pin', {'threadId': OTHER_THREAD, 'pinned': True})

        def pin_chat():
            pin.do_POST()
            pinned.set()

        worker = threading.Thread(target=mode.do_POST)
        independent = threading.Thread(target=pin_chat)
        with patch.object(self.app.desktop_data, 'check'), patch.object(self.app.chats, 'get'), \
             patch.object(self.app.commands.execution.controls, 'change_mode', side_effect=change_mode), patch.object(self.app.commands.chats, 'pin'):
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                independent.start()
                self.assertTrue(pinned.wait(2))
                pin.reply.assert_called_once_with(200, {'ok': True})
            finally:
                release.set()
                worker.join()
                if independent.ident is not None:
                    independent.join()

    def test_poll_is_bounded_and_full_prompt_requires_authorization(self):
        with tempfile.TemporaryDirectory() as directory, self.using_panel(data=Path(directory)):
            for index in range(14):
                request_id = f'{index:08x}-1111-4111-8111-111111111111'
                self.seed_request(request_id, threadId=THREAD, chatTitle='Test',
                                  status='waiting_for_chat' if index == 0 else 'completed',
                                  prompt='Saved prompt')
            runs = list(map(run_v3, self.app.queries.runs()))
            self.assertEqual(len(runs), 11)
            self.assertEqual(sum(run['terminal'] for run in runs), 10)
            self.assertTrue(all(run['hasPrompt'] and 'prompt' not in run for run in runs))
            detail = self.handler('/api/request/' + request_id)
            del detail.context
            detail.do_GET()
            self.assertEqual(detail.reply.call_args.args[0], 401)
            detail.context = lambda: CommandContext(Principal.LOCAL_OPERATOR)
            detail.do_GET()
            detail.reply.assert_called_with(200, {'prompt': 'Saved prompt'})
