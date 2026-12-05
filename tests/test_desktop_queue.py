import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
import fcntl

spec = importlib.util.spec_from_file_location('desktop_queue', Path(__file__).resolve().parents[1]/'src/desktop_queue.py')
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)
ASTRA = {'model':'gpt-6-astra','effort':'xhigh','ui':{'model':'GPT-6 Astra','effort':'Extra High','level':4}}
SOL = {'model':'gpt-6.2-sol','effort':'medium','ui':{'model':'GPT-6.2 Sol','effort':'Medium','level':2}}


class DesktopQueueTests(unittest.TestCase):
    def exercise(self, configs, late=None, fail_send=False, deleted=False, interrupted=False, paused=False, manual=None, previous=None, external=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/'.local/panel';data.mkdir(parents=True)
            events=[]; native={}; turns={}; current=['gpt-6-astra','medium']; tick=0
            def add(index, config):
                path=data/str(index)/'request.json';path.parent.mkdir()
                batch.write(path,{'requestId':str(index),'threadId':'thread','createdAt':index,
                    'status':'waiting_for_chat','prompt':'prompt '+str(index),'action':{'execution':config}})
            for i,config in enumerate(configs):add(i,config)
            if paused:batch.write(data/'thread-thread-paused.json',{'reason':'user stop'})
            if previous:batch.write(data/'thread-thread-manual-mode.json',dict(previous,revision='old'))
            cycle=SimpleNamespace(BASELINE=('gpt-6-astra','medium'))
            def configure(config):
                cycle.REVIEW=(config['model'],config['effort']);cycle.REVIEW_UI=config['ui']
            def choose():
                current[:]=cycle.REVIEW;events.append(('model',cycle.REVIEW))
            def query(database, sql, args=()):
                if 'max(rollout_ordinal)' in sql:return [(0,)]
                if 'queued_items' in sql:return [(key,) for key in native]
                if 'select status' in sql:return [('interrupted' if interrupted else 'completed',)]
                if "inProgress" in sql:return [('original-turn',)] if tick==0 else []
                raise AssertionError(sql)
            def send(args, **kwargs):
                if fail_send:raise TimeoutError('uncertain send')
                prompt=args[-1];queue_id=str(len(events))
                native[queue_id]=prompt;events.append(('send',prompt,tuple(current)))
                return SimpleNamespace(returncode=0,stdout='Queued message '+queue_id+' for thread',stderr='')
            def sleep(_):
                nonlocal tick
                # Neither UI lock may be held while Desktop executes the group.
                for name in ['ui-cycle.lock','ui-navigation.lock']:
                    with (root/'.local'/name).open('a') as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                tick+=1
                for queue_id,prompt in native.items():
                    if not deleted:turns[prompt]=queue_id
                native.clear()
                if tick==1 and late:add(len(configs),late)
                if tick==1 and manual:
                    current[:]=[manual['model'],manual['effort']]
                    if not external:batch.write(data/'thread-thread-manual-mode.json',dict(manual,revision='new'))
                self.assertLess(tick,10)
            def preset(name, values=None):
                if name=='resume_queue':events.append(('resume',))
                if name=='restore':
                    current[:]=[previous['model'],previous['effort']] if previous else cycle.BASELINE;events.append(('restore',))
            cycle.configure_execution=configure;cycle.apply_review=choose
            cycle.open_test_chat=lambda:events.append(('open',))
            cycle.wait_settings=lambda expected:self.assertEqual(tuple(current),expected)
            cycle.settings=lambda:tuple(current);cycle.query=query
            cycle.find_turn=lambda prompt,after:turns.get(prompt)
            cycle.preset=preset
            with patch.object(batch.subprocess,'run',side_effect=send),patch.object(batch.time,'sleep',side_effect=sleep), patch.object(batch.time,'monotonic',side_effect=lambda:tick*11):
                if paused or interrupted:
                    with self.assertRaisesRegex(RuntimeError,'deliberately paused'):batch.run(root,data,'thread',cycle,'codex')
                elif external:
                    with self.assertRaisesRegex(RuntimeError,'outside the panel'):batch.run(root,data,'thread',cycle,'codex')
                elif fail_send:
                    with self.assertRaises(TimeoutError):batch.run(root,data,'thread',cycle,'codex')
                else:batch.run(root,data,'thread',cycle,'codex')
            states=[batch.read(path) for path in sorted(data.glob('*/request.json'))]
            return events,states

    def test_busy_chat_receives_entire_group_before_completion(self):
        events,states=self.exercise([ASTRA,ASTRA])
        self.assertEqual(len([e for e in events if e[0]=='model']),1)
        self.assertEqual(len([e for e in events if e[0]=='send']),2)
        self.assertEqual(events[-1],('restore',))
        self.assertTrue(all(s['status']=='completed' for s in states))

    def test_different_models_preserve_request_order_and_restore_once(self):
        events,states=self.exercise([ASTRA,SOL,ASTRA])
        self.assertEqual([e[1] for e in events if e[0]=='model'],
                         [('gpt-6-astra','xhigh'),('gpt-6.2-sol','medium'),('gpt-6-astra','xhigh')])
        self.assertEqual(len([e for e in events if e[0]=='restore']),1)
        self.assertTrue(all(s['status']=='completed' for s in states))

    def test_late_same_model_joins_current_group(self):
        events,states=self.exercise([ASTRA],late=ASTRA)
        self.assertEqual(len([e for e in events if e[0]=='model']),1)
        self.assertEqual(len([e for e in events if e[0]=='send']),2)

    def test_uncertain_delivery_is_recorded_without_resending(self):
        events,states=self.exercise([ASTRA],fail_send=True)
        self.assertEqual(states[0]['status'],'needs_attention')
        self.assertNotIn(('restore',),events)

    def test_deleted_messages_do_not_fail_entire_group(self):
        events,states=self.exercise([ASTRA,ASTRA],deleted=True)
        self.assertTrue(all(state['status']=='cancelled' for state in states))
        self.assertEqual(len([event for event in events if event[0]=='send']),2)
        self.assertEqual(events[-1],('restore',))

    def test_interrupted_turn_never_resumes_or_restores(self):
        events, states = self.exercise([ASTRA, ASTRA], interrupted=True)
        self.assertNotIn(('resume',), events)
        self.assertNotIn(('restore',), events)
        self.assertEqual(states[0]['status'], 'failed_group')
        self.assertEqual(states[1]['status'], 'needs_attention')

    def test_persisted_stop_blocks_worker_after_restart(self):
        events, states = self.exercise([ASTRA], paused=True)
        self.assertEqual(events, [])
        self.assertEqual(states[0]['status'], 'needs_attention')

    def test_manual_change_keeps_processing_and_skips_medium(self):
        events, states = self.exercise([ASTRA, ASTRA], manual=SOL, late=ASTRA)
        self.assertTrue(all(s['status']=='completed' for s in states))
        self.assertEqual(len([e for e in events if e[0]=='send']),3)
        self.assertEqual([e[2] for e in events if e[0]=='send'][-1],('gpt-6.2-sol','medium'))
        self.assertNotIn(('restore',),events)

    def test_manual_choice_overrides_later_model_groups(self):
        events, states = self.exercise([ASTRA, SOL, ASTRA],manual=SOL)
        self.assertEqual([e[1] for e in events if e[0]=='model'],
            [('gpt-6-astra','xhigh'),('gpt-6.2-sol','medium'),('gpt-6.2-sol','medium')])
        self.assertTrue(all(s['status']=='completed' for s in states))
        self.assertNotIn(('restore',),events)

    def test_prior_manual_preference_restored_after_new_action(self):
        events, states = self.exercise([ASTRA],previous=SOL)
        self.assertEqual(events[-1],('restore',))
        self.assertEqual(states[0]['status'],'completed')

    def test_unconfirmed_external_change_still_requires_attention(self):
        events, states = self.exercise([ASTRA],manual=SOL,external=True)
        self.assertEqual(states[0]['status'],'needs_attention')
        self.assertNotIn(('restore',),events)

    def test_manual_mode_does_not_resume_interrupted_queue(self):
        events, states = self.exercise([ASTRA,ASTRA],manual=SOL,interrupted=True)
        self.assertNotIn(('restore',),events)
        self.assertNotIn(('resume',),events)
