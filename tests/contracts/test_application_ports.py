"""Core behavior with in-memory ports: no files, SQL, CLI or Desktop."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from panel.modules.chats.application import ChatMetadata, ChatView
from panel.modules.actions.application import ResolvedAction
from panel.modules.execution.application.execution import SubmitAction, ExecutionCommands
from panel.modules.execution.application.cancel import press as execute
from panel.modules.execution.domain.execution import ActionSnapshot
from panel.modules.execution.domain.cancellation import CancellationOperation, CancellationTarget
from panel.modules.execution.application.storage import RequestIdentity
from panel.modules.shared.errors import RequestConflict


class Admission:
    def __init__(self): self.records = {}
    def identity(self, rid):
        request = self.records.get(rid)
        return RequestIdentity(request.chat.id, request.snapshot.action_id) if request else None
    def paused(self, tid): return False
    def create_request(self, value, binding, title):
        self.records[value.request_id] = value
        return True


class ApplicationPortTests(unittest.TestCase):
    def test_idempotent_admission_preserves_snapshot(self):
        store = Admission()
        catalog = SimpleNamespace(resolve=lambda key: ResolvedAction(ActionSnapshot(key, 'original', None), {'id': key}))
        command = SubmitAction('id', 'chat', 'review')
        events = []
        scheduling = SimpleNamespace(reap=lambda: events.append('reap'),
                                     schedule=lambda thread: events.append(thread))
        commands = ExecutionCommands(store, catalog, lambda tid: ChatView(ChatMetadata(tid, 'Chat')), None,
                                     scheduling, None, None, nullcontext(), lambda: 123, None)
        self.assertTrue(commands.submit(command))
        catalog.resolve = lambda key: self.fail('retry resolved catalog')
        commands.chats = lambda tid: self.fail('retry queried chat')
        self.assertFalse(commands.submit(command))
        self.assertEqual(events, ['reap', 'chat'])
        self.assertEqual(store.records['id'].snapshot.prompt, 'original')
        self.assertEqual(store.records['id'].created_at, 123)
        with self.assertRaises(RequestConflict):
            commands.submit(SubmitAction('id', 'other', 'review'))

    def test_stop_persists_pause_before_external_effect_even_if_ack_fails(self):
        events=[]
        op=CancellationOperation('op', 'requested', kind='stop',
                                 expected=CancellationTarget('running', turn_id='turn'))
        def press(operation):
            events.append('press')
            raise TimeoutError('UI acknowledgement missing')
        effects=SimpleNamespace(locate=lambda:op.expected,open_chat=lambda:None,title=lambda:'Test',
            prepare=lambda op, pause:events.extend(['pause', 'save'] if pause else ['save']),
            save=lambda op:events.append('finish'),press=press)
        with self.assertRaises(TimeoutError): execute(op,effects,SimpleNamespace(time=lambda:100))
        self.assertEqual(events,['pause','save','press'])
