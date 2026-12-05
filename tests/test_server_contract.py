import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_panel import panel

THREAD = '11111111-1111-4111-8111-111111111111'
OTHER_THREAD = '22222222-2222-4222-8222-222222222222'


def handler(path, body=None):
    instance = object.__new__(panel.Handler)
    raw = json.dumps(body).encode()
    instance.path = path
    instance.headers = {'Content-Length': str(len(raw))}
    instance.rfile = io.BytesIO(raw)
    instance.authorized = lambda: True
    instance.same_origin = lambda: True
    instance.reply = Mock()
    return instance


class ServerContractTests(unittest.TestCase):
    def test_waiting_for_desktop_does_not_block_pin_in_another_chat(self):
        entered = threading.Event()
        release = threading.Event()
        pinned = threading.Event()

        def change_mode(*_):
            entered.set()
            release.wait(5)

        mode = handler('/api/mode', {'threadId': THREAD, 'mode': 'light'})
        pin = handler('/api/pin', {'threadId': OTHER_THREAD, 'pinned': True})

        def pin_chat():
            pin.do_POST()
            pinned.set()

        worker = threading.Thread(target=mode.do_POST)
        independent = threading.Thread(target=pin_chat)
        with patch.object(panel, 'check_databases'), patch.object(panel, 'chat'), \
             patch.object(panel, 'change_mode', side_effect=change_mode), patch.object(panel, 'set_pinned'):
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

    def test_one_worker_per_chat_and_new_dispatch_after_reaping(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(panel, 'DATA', Path(directory)), patch.object(panel, 'WORKERS', {}), \
             patch.object(panel.subprocess, 'Popen') as spawn:
            first, second = Mock(), Mock()
            first.poll.return_value = None
            spawn.side_effect = [first, second]
            for index in range(2):
                path = panel.DATA / str(index) / 'request.json'
                path.parent.mkdir()
                panel.atomic(path, {'threadId': THREAD, 'status': 'waiting_for_chat', 'createdAt': index})
            self.assertTrue(panel.schedule(THREAD))
            self.assertFalse(panel.schedule(THREAD))
            self.assertEqual(spawn.call_count, 1)
            path = panel.DATA / '0' / 'request.json'
            panel.atomic(path, {'threadId': THREAD, 'status': 'completed'})
            first.poll.return_value = 0
            panel.reap_workers()
            self.assertNotIn(THREAD, panel.WORKERS)
            self.assertTrue(panel.schedule(THREAD))
            self.assertEqual(panel.WORKERS[THREAD][1].parent.name, '1')

    def test_nonzero_worker_exit_leaves_uncertain_delivery_intact(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(panel, 'DATA', Path(directory)):
            path = panel.DATA / 'request' / 'request.json'
            path.parent.mkdir()
            panel.atomic(path, {'threadId': THREAD, 'status': 'waiting_for_chat'})
            journal = panel.delivery_path(path)
            panel.atomic(journal, {'phase': 'enqueueing', 'prompt': 'possibly sent'})
            child = Mock()
            child.poll.return_value = 1
            with patch.object(panel, 'WORKERS', {THREAD: (child, path)}), self.assertLogs(panel.LOGGER):
                panel.reap_workers()
                self.assertFalse(panel.WORKERS)
                self.assertFalse(panel.schedule(THREAD))
            self.assertEqual(panel.read(journal)['prompt'], 'possibly sent')

    def test_poll_is_bounded_and_full_prompt_requires_authorization(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(panel, 'DATA', Path(directory)):
            for index in range(14):
                request_id = f'{index:08x}-1111-4111-8111-111111111111'
                path = panel.DATA / request_id / 'request.json'
                path.parent.mkdir()
                panel.atomic(path, {
                    'requestId': request_id, 'threadId': THREAD, 'chatTitle': 'Test',
                    'status': 'waiting_for_chat' if index == 0 else 'completed',
                    'prompt': 'Saved prompt',
                })
            runs = panel.runs()
            self.assertEqual(len(runs), 11)
            self.assertEqual(sum(run['terminal'] for run in runs), 10)
            self.assertTrue(all(run['hasPrompt'] and 'prompt' not in run for run in runs))
            detail = handler('/api/request/' + request_id)
            detail.authorized = lambda: False
            detail.do_GET()
            self.assertEqual(detail.reply.call_args.args[0], 401)
            detail.authorized = lambda: True
            detail.do_GET()
            detail.reply.assert_called_with(200, {'prompt': 'Saved prompt'})
