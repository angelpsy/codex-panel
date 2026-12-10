from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from panel.adapters.outbound.legacy_records import LegacyProfileCodec
from panel.adapters.outbound.sqlite_runtime import SQLiteRecords, SQLiteStepStore
from panel.adapters.outbound.sqlite_store import SQLiteStore
from panel.modules.execution.application.execution_ports import DeliveryConfirmed, DeliveryEnvelope, HistoryMatch, PreparedProfile, TurnObservation
from panel.modules.execution.application.queue_steps import QueueCoordinator
from panel.modules.execution.domain.execution import BASELINE, ExecutionProfile, QueueEntry, SessionPhase
from panel.modules.execution.application.storage import (EffectContext, EffectKind, ReplacedEffectSession,
                                                          StaleExternalEffect, StorageConflict)
from panel.modules.execution.domain.state import ATTENTION, OUTCOME_UNKNOWN, TERMINAL
from panel.modules.execution.domain.state import WAITING


THREAD = 'thread'
ASTRA = dict(model='gpt-6-astra', effort='xhigh')
SOL = dict(model='gpt-6.2-sol', effort='medium')


class WorkerLost(BaseException):
    """Simulate process loss without invoking the normal failure handler."""


class Simulation:
    def __init__(self):
        self.now = 100
        self.model = BASELINE
        self.events = []
        self.messages = {}
        self.turns = {}
        self.duplicate = False
        self.crash_at = None
        self.outcome = "completed"
        self.on_wait = lambda: None

    def interrupt(self, stage):
        if self.crash_at == stage:
            self.crash_at = None
            raise WorkerLost(stage)

    def time(self): return self.now
    def monotonic(self): return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.on_wait()
        for key, prompt in self.messages.items():
            self.turns[prompt] = key
        self.messages.clear()

    def configure(self, profile):
        self.target = (profile['model'], profile['effort'])

    def apply(self):
        self.model = self.target
        self.events.append(('model', self.model))
        self.interrupt('after_profile')

    def restore(self, manual):
        self.model = BASELINE if not manual else (manual['model'], manual['effort'])
        self.events.append(('restore', self.model))
        self.interrupt('after_restore')

    def resume(self):
        self.events.append(('resume',))
        self.interrupt('after_resume')

    def send(self, thread, envelope):
        self.interrupt('before_cli')
        key = str(len(self.events))
        self.messages[key] = envelope.prompt
        self.events.append(('send', envelope.prompt, self.model))
        self.interrupt('after_cli')
        return DeliveryConfirmed(key)

    def control(self):
        def prepare(selection):
            return PreparedProfile(selection.nominal_profile, None)

        def apply(prepared):
            self.target = prepared.profile.settings
            self.apply()

        return SimpleNamespace(prepare_profile=prepare, apply_profile=apply,
            default_selection=lambda:LegacyProfileCodec.decode(ASTRA),
            wait_profile=lambda expected:None, open_chat=lambda:None,
            restore_profile=lambda selection:self.restore(LegacyProfileCodec.encode(selection)),
            resume_queue=self.resume)

    def observer(self):
        def match_history(thread, prompt, checkpoint):
            turn = self.turns.get(prompt)
            matches = {turn} if turn else set()
            if self.duplicate and turn:
                matches.add('duplicate-turn')
            return HistoryMatch(frozenset(matches))

        return SimpleNamespace(queued=lambda thread: frozenset(self.messages), active=lambda thread: (),
            profile=lambda thread: ExecutionProfile(*self.model),
            history_checkpoint=lambda thread: 0, match_history=match_history,
            observe_status=lambda thread, turn: TurnObservation(turn, self.outcome))

    def delivery(self):
        return SimpleNamespace(prepare=lambda key, prompt:DeliveryEnvelope(prompt, key), send=self.send)


def request(key, config):
    return dict(requestId=key, threadId=THREAD, status=WAITING, prompt=key,
                actionId='review', changeModel=config.get('changeModel', True),
                action={'execution':{k:v for k,v in config.items() if k != 'changeModel'}})


class MemoryStepStore:
    """Test adapter for the same execution port used by SQLite."""
    def __init__(self, entries):
        self.entries = {}
        for key, profile in entries:
            self.entries[key] = QueueEntry(key, WAITING, key, LegacyProfileCodec.decode(profile))
        self.current = None
        self.revision = -1
        self.evidence = {}
        self.pause = None
        self.generation = 0

    def session(self):
        return self.current

    def pending(self):
        return [entry for key, entry in self.entries.items()
                if entry.status not in TERMINAL | {OUTCOME_UNKNOWN}
                and (entry.status != ATTENTION or key in self.evidence)]

    def manual_mode(self): return None
    def paused(self): return self.pause is not None
    def cancelling(self): return False

    def store_profile(self, key, config):
        self.entries[key] = replace(self.entries[key], config=config)

    def journals(self, keys):
        return {key: self.evidence[key] for key in keys}

    def effect_context(self):
        return EffectContext(self.generation, self.manual_mode(), paused=self.paused())

    def check_effect(self, session, effect):
        if self.current != session or session.phase != effect.prepared_phase:
            raise ReplacedEffectSession('Session was replaced')
        if (effect.context != self.effect_context() or not effect.context.permits(effect.kind)
                or session.effect_generation != effect.context.generation):
            raise StaleExternalEffect(effect.kind)
        if effect.kind is EffectKind.SEND_MESSAGE and self.evidence[effect.request_id].phase != 'enqueueing':
            raise StaleExternalEffect(effect.kind)
        if effect.kind is EffectKind.RESUME_QUEUE and effect.queue_signature not in session.resumed:
            raise StaleExternalEffect(effect.kind)

    def commit(self, session, *, deliveries=None, unsent_error=None, pause=None, effect=None):
        previous = self.current.revision if self.current else -1
        if session.revision != previous:
            raise StorageConflict('Session was replaced')
        if effect is not None and (effect.context != self.effect_context() or not effect.context.permits(effect.kind)):
            raise StaleExternalEffect(effect.kind)
        for key, evidence in (deliveries or {}).items():
            self.evidence[key] = evidence
            self.entries[key] = replace(self.entries[key], status=evidence.phase)
        if unsent_error is not None:
            key, _ = unsent_error
            self.entries[key] = replace(self.entries[key], status=ATTENTION)
        if pause is not None:
            self.pause = pause
            self.generation += 1
        generation = effect.context.generation if effect is not None else None
        self.revision += 1
        committed = replace(session, revision=self.revision, effect_generation=generation)
        self.current = None if session.phase in (SessionPhase.DONE, SessionPhase.HALTED) else committed
        return committed


class QueueStepTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = SQLiteStore(self.root / 'panel.sqlite')
        self.database.initialize()
        self.desktop = Simulation()

    def submit(self, key, config=ASTRA):
        with self.database.transaction() as tx:
            tx.admit(request(key, config))

    def coordinator(self):
        # Reopen SQLite and discard all worker-side state at every wake.
        database = SQLiteStore(self.database.path)
        store = SQLiteStepStore(SQLiteRecords(database, self.root), THREAD)
        return QueueCoordinator(THREAD, self.desktop.control(), self.desktop.observer(),
                                store, self.desktop.delivery(), nullcontext, self.desktop)

    def drain(self):
        for _ in range(20):
            worker = self.coordinator()
            worker.run_ready('one')
            session = worker.store.session()
            if not session:
                return
            self.assertGreater(session.not_before, self.desktop.time())
            self.desktop.sleep(session.not_before - self.desktop.time())
        self.fail('execution session did not finish')

    def journal(self, key='one'):
        with self.database.snapshot() as tx:
            return tx.delivery(key)

    def test_current_settings_never_apply_or_restore_and_survive_restart(self):
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory:
                entries = [('one', dict(ASTRA, changeModel=False)), ('two', dict(ASTRA, changeModel=False))]
                simulator, worker = self.shared_worker(backend, entries, Path(directory))
                simulator.model = ('custom-model', 'custom-effort')
                for _ in range(20):
                    worker().run_ready('one')
                    session = worker().store.session()
                    if session is None:
                        break
                    # External settings remain owned by Desktop in this mode.
                    simulator.model = ('another-model', 'high')
                    simulator.sleep(session.not_before - simulator.time())
                else:
                    self.fail('current-settings session did not finish')
                self.assertEqual([event[0] for event in simulator.events].count('send'), 2)
                self.assertFalse(any(event[0] in ('model', 'restore') for event in simulator.events))
                self.assertEqual(simulator.model, ('another-model', 'high'))
                self.assertTrue(all(j.phase == 'completed_group' for j in worker().store.journals(['one', 'two']).values()))

    def test_mixed_groups_restore_only_settings_owned_by_panel(self):
        self.submit('one', ASTRA)
        self.submit('two', dict(ASTRA, changeModel=False))
        self.drain()
        self.assertEqual([event[0] for event in self.desktop.events].count('send'), 2)
        self.assertEqual([event[0] for event in self.desktop.events].count('model'), 1)
        self.assertEqual([event[0] for event in self.desktop.events].count('restore'), 1)
        self.assertEqual(self.desktop.model, BASELINE)

    def test_current_settings_uncertain_delivery_is_never_repeated(self):
        self.submit('one', dict(ASTRA, changeModel=False))
        self.desktop.crash_at = 'after_cli'
        with self.assertRaises(WorkerLost):
            self.coordinator().run_ready('one')
        with self.assertRaises(RuntimeError):
            self.coordinator().run_ready('one')
        self.assertEqual([event[0] for event in self.desktop.events], ['send'])

    def test_busy_group_late_admission_and_a_b_a(self):
        for key, profile in [('one', ASTRA), ('two', ASTRA), ('three', SOL), ('four', ASTRA)]:
            self.submit(key, profile)

        def late():
            self.desktop.on_wait = lambda: None
            self.submit('five', ASTRA)

        self.desktop.on_wait = late
        self.drain()
        for key in ('one', 'two', 'three', 'four', 'five'):
            self.assertEqual(self.journal(key)['phase'], 'completed')
        self.assertEqual(list(exercise_result_phases(self.desktop.events)),
                         ['model', 'send', 'send', 'resume', 'model', 'send', 'resume',
                          'model', 'send', 'send', 'resume', 'restore'])

    def shared_worker(self, backend, entries, root):
        simulator = Simulation()
        if backend == 'memory':
            store = MemoryStepStore(entries)
            open_store = lambda: store
        else:
            database = SQLiteStore(root / 'panel.sqlite')
            database.initialize()
            with database.transaction() as tx:
                for key, config in entries:
                    tx.admit(request(key, config))
            # Discard adapter-side state between wakes and crash recovery.
            open_store = lambda: SQLiteStepStore(SQLiteRecords(SQLiteStore(database.path), root), THREAD)

        def worker():
            return QueueCoordinator(THREAD, simulator.control(), simulator.observer(),
                                    open_store(), simulator.delivery(), nullcontext, simulator)

        return simulator, worker

    def test_shared_group_delivery_and_profile_restoration(self):
        entries = [('one', ASTRA), ('two', SOL), ('three', ASTRA)]
        expected = None
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory:
                simulator, worker = self.shared_worker(backend, entries, Path(directory))
                for _ in range(20):
                    worker().run_ready('one')
                    session = worker().store.session()
                    if session is None:
                        break
                    simulator.sleep(session.not_before - simulator.time())
                else:
                    self.fail('The execution adapter did not settle')
                self.assertEqual(simulator.model, BASELINE)
                journal = worker().store.journals([key for key, _ in entries])
                self.assertTrue(all(outcome.phase == 'completed' for outcome in journal.values()))
                trace = simulator.events, journal
                if expected is None:
                    expected = trace
                else:
                    self.assertEqual(trace, expected)

    def test_shared_focus_failure_in_later_group_skips_only_unsent_request(self):
        entries = [('one', ASTRA), ('two', SOL), ('three', ASTRA)]
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory:
                simulator, worker = self.shared_worker(backend, entries, Path(directory))
                worker().run_ready('one')
                simulator.sleep(2)

                group = worker()
                def fail_profile(_prepared):
                    raise RuntimeError('Codex did not become frontmost')

                group.control.apply_profile = fail_profile
                with self.assertRaisesRegex(RuntimeError, 'did not become frontmost'):
                    group.run_ready('one')
                self.assertEqual([entry.key for entry in worker().store.pending()], ['three'])
                self.assertEqual(worker().store.journals(['one'])['one'].turn_status, 'completed')

                worker().run_ready('three')
                simulator.sleep(2)
                worker().run_ready('three')
                self.assertEqual(worker().store.journals(['three'])['three'].phase, 'completed')
                self.assertEqual([event[1] for event in simulator.events if event[0] == 'send'], ['one', 'three'])

    def test_shared_interrupted_turn_keeps_pause_and_does_not_resume_again(self):
        for backend in ('sqlite', 'memory'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as directory:
                simulator, worker = self.shared_worker(backend, [('one', ASTRA), ('two', ASTRA)],
                                                       Path(directory))
                simulator.outcome = 'interrupted'
                worker().run_ready('one')
                simulator.sleep(2)
                before = list(simulator.events)
                with self.assertRaisesRegex(RuntimeError, 'deliberately paused'):
                    worker().run_ready('one')
                self.assertEqual(simulator.events, before)
                self.assertEqual(worker().store.journals(['one'])['one'].turn_status, 'interrupted')
                self.assertTrue(worker().store.paused())

    def test_legacy_bindings_still_separate_groups_with_the_same_model(self):
        self.submit('one', dict(ASTRA, ui={'level': 3}))
        self.submit('two', dict(ASTRA, ui={'level': 4}))
        self.drain()
        effects = [event[0] for event in self.desktop.events]
        self.assertEqual(effects, ['model', 'send', 'resume', 'model', 'send', 'resume', 'restore'])

    def test_pause_after_prepare_prevents_first_or_repeated_send(self):
        self.submit('one')
        worker = self.coordinator()
        original_check = worker.store.check_effect

        def pause(session, effect):
            if effect.kind is EffectKind.SEND_MESSAGE:
                with self.database.transaction() as tx:
                    tx.save_chat(THREAD, 'paused', {'reason': 'Stop'})
            original_check(session, effect)

        worker.store.check_effect = pause
        with self.assertRaisesRegex(ValueError, 'до отправки'):
            worker.run_ready('one')
        self.assertEqual(self.journal()['phase'], 'needs_attention')
        self.coordinator().run_ready('one')
        self.assertFalse(any(event[0] == 'send' for event in self.desktop.events))

    def test_pause_added_and_cleared_still_invalidates_prepared_profile(self):
        self.submit('one')
        worker = self.coordinator()
        original = worker.store.check_effect

        def change_generation(session, effect):
            if effect.kind is EffectKind.APPLY_PROFILE:
                with self.database.transaction() as tx:
                    tx.save_chat(THREAD, 'paused', {'reason': 'Stop'})
                    tx.remove_chat(THREAD, 'paused')
            original(session, effect)

        worker.store.check_effect = change_generation
        with self.assertRaisesRegex(StaleExternalEffect, 'до переключения профиля'):
            worker.run_ready('one')
        self.assertEqual(self.desktop.events, [])
        self.assertFalse(worker.store.paused())

    def test_new_session_revision_cannot_be_halted_by_old_profile_effect(self):
        self.submit('one')
        worker = self.coordinator()
        original = worker.store.check_effect

        def replace_revision(session, effect):
            if effect.kind is EffectKind.APPLY_PROFILE:
                with self.database.transaction() as tx:
                    current = tx.active_session(THREAD)
                    tx.save_session(THREAD, current['revision'], current)
            original(session, effect)

        worker.store.check_effect = replace_revision
        worker.run_ready('one')
        self.assertEqual(self.desktop.events, [])
        self.assertIs(worker.store.session().phase, SessionPhase.APPLYING)

    def test_prepared_send_rechecks_the_desktop_profile(self):
        self.submit('one')
        worker = self.coordinator()
        original = worker.store.commit

        def prepare_then_change_profile(session, **updates):
            result = original(session, **updates)
            effect = updates.get('effect')
            if effect and effect.kind is EffectKind.SEND_MESSAGE:
                self.desktop.model = (SOL['model'], SOL['effort'])
            return result

        worker.store.commit = prepare_then_change_profile
        with self.assertRaisesRegex(RuntimeError, 'outside the panel'):
            worker.run_ready('one')
        self.assertEqual([event[0] for event in self.desktop.events], ['model'])
        self.assertEqual(self.journal()['phase'], 'needs_attention')

    def test_cancel_barrier_after_resume_prepare_prevents_resume(self):
        self.submit('one')
        worker = self.coordinator()
        original = worker.store.check_effect

        def begin_cancellation_before_resume(session, effect):
            if effect.kind is EffectKind.RESUME_QUEUE:
                with self.database.transaction() as tx:
                    tx.save_chat(THREAD, 'cancel', {'requestId': 'one', 'operationId': 'delete'})
            original(session, effect)

        worker.store.check_effect = begin_cancellation_before_resume
        worker.run_ready('one')
        self.assertEqual([event[0] for event in self.desktop.events], ['model', 'send'])
        self.assertTrue(worker.store.cancelling())
        self.assertEqual(len(worker.store.session().resumed), 1)
        self.assertEqual(self.journal()['phase'], 'desktop_queued')

    def test_confirmed_manual_choice_after_restore_prepare_prevents_restore(self):
        self.submit('one')
        worker = self.coordinator()
        original = worker.store.check_effect

        def confirm_manual_before_restore(session, effect):
            if effect.kind is EffectKind.RESTORE_PROFILE:
                with self.database.transaction() as tx:
                    tx.confirm_manual(THREAD, None, dict(ASTRA, revision='second-choice'))
            original(session, effect)

        worker.store.check_effect = confirm_manual_before_restore
        worker.run_ready('one')
        self.desktop.sleep(2)
        with self.assertRaisesRegex(StaleExternalEffect, 'до возврата профиля'):
            worker.run_ready('one')
        self.assertFalse(any(event[0] == 'restore' for event in self.desktop.events))
        self.assertEqual(self.journal()['turnStatus'], 'completed')
        self.assertEqual(self.journal()['phase'], 'completed_group')
        self.assertEqual(self.desktop.model, (ASTRA['model'], ASTRA['effort']))

    def test_shared_cli_loss_before_and_after_accept_never_resends_prepared_message(self):
        for backend in ('sqlite', 'memory'):
            for point, expected_sends in [('before_cli', 0), ('after_cli', 1)]:
                with self.subTest(backend=backend, crash=point), tempfile.TemporaryDirectory() as directory:
                    simulator, worker = self.shared_worker(backend, [('one', ASTRA)], Path(directory))
                    simulator.crash_at = point
                    with self.assertRaises(WorkerLost):
                        worker().run_ready('one')
                    self.assertEqual(worker().store.journals(['one'])['one'].phase, 'enqueueing')
                    with self.assertRaisesRegex(RuntimeError, 'before saving the receipt'):
                        worker().run_ready('one')
                    worker().run_ready('one')
                    self.assertEqual(worker().store.journals(['one'])['one'].phase, 'needs_attention')
                    self.assertEqual(sum(event[0] == 'send' for event in simulator.events), expected_sends)

    def test_restart_after_profile_and_restore_does_not_repeat_effects(self):
        self.submit('one')
        self.desktop.crash_at = 'after_profile'
        with self.assertRaises(WorkerLost):
            self.coordinator().run_ready('one')
        self.desktop.crash_at = 'after_restore'
        with self.assertRaises(WorkerLost):
            self.drain()
        self.assertEqual(self.journal()['phase'], 'completed_group')
        self.drain()
        self.assertEqual(self.journal()['phase'], 'completed')
        self.assertEqual(sum(event[0] == 'model' for event in self.desktop.events), 1)
        self.assertEqual(sum(event[0] == 'restore' for event in self.desktop.events), 1)
        self.assertEqual(sum(event[0] == 'send' for event in self.desktop.events), 1)

    def test_receipt_and_resume_signature_survive_restart(self):
        self.submit('one')
        self.desktop.crash_at = 'after_resume'
        with self.assertRaises(WorkerLost):
            self.coordinator().run_ready('one')
        self.assertEqual(self.journal()['phase'], 'desktop_queued')
        self.drain()
        self.assertEqual(self.journal()['phase'], 'completed')
        self.assertEqual(sum(event[0] == 'resume' for event in self.desktop.events), 1)
        self.assertEqual(sum(event[0] == 'send' for event in self.desktop.events), 1)

    def test_confirmed_manual_choice_between_workers_is_preserved(self):
        self.submit('one')
        self.submit('two', SOL)
        self.coordinator().run_ready('one')
        self.desktop.sleep(2)
        self.desktop.model = (SOL['model'], SOL['effort'])
        with self.database.transaction() as tx:
            tx.confirm_manual(THREAD, None, dict(SOL, revision='new'))
        self.drain()
        self.assertEqual(self.journal('two')['restoreTarget'], list(self.desktop.model))
        self.assertTrue(self.journal('two')['manualModePreserved'])
        self.assertFalse(any(event[0] == 'restore' for event in self.desktop.events))

    def test_pause_between_workers_does_not_resume_or_restore(self):
        self.submit('one')
        self.coordinator().run_ready('one')
        before = list(self.desktop.events)
        with self.database.transaction() as tx:
            tx.save_chat(THREAD, 'paused', {'reason': 'stop'})
        self.desktop.now += 2
        with self.assertRaisesRegex(RuntimeError, 'deliberately paused'):
            self.coordinator().run_ready('one')
        self.assertEqual(self.desktop.events, before)
        self.assertEqual(self.journal()['phase'], 'needs_attention')
        self.assertTrue(self.coordinator().store.paused())

    def test_missing_native_messages_stay_unknown_and_restore_baseline(self):
        self.submit('one')
        self.submit('two')
        self.desktop.on_wait = self.desktop.messages.clear
        self.drain()
        self.assertEqual([self.journal(key)['phase'] for key in ('one', 'two')], ['outcome_unknown', 'outcome_unknown'])
        self.assertEqual(self.desktop.model, BASELINE)
        self.assertIsNone(self.coordinator().store.session())
        self.desktop.on_wait = lambda: None
        self.submit('later')
        self.drain()
        self.assertEqual([event[1] for event in self.desktop.events if event[0] == 'send'],
                         ['one', 'two', 'later'])
        self.assertEqual(self.journal('one')['phase'], 'outcome_unknown')
        self.assertEqual(self.journal('later')['phase'], 'completed')

    def test_ambiguous_history_requires_attention_without_another_send(self):
        self.submit('one')
        self.desktop.duplicate = True
        with self.assertRaisesRegex(RuntimeError, 'Duplicate matching turns'):
            self.drain()
        self.assertEqual(self.journal()['phase'], 'needs_attention')
        self.assertEqual([event[1] for event in self.desktop.events if event[0] == 'send'], ['one'])

    def test_history_without_known_turn_status_cannot_settle_a_delivery(self):
        self.submit('one')
        self.desktop.outcome = None
        self.drain()
        self.assertIn('one', self.desktop.turns)
        self.assertEqual(self.journal()['phase'], 'outcome_unknown')
        self.assertEqual([event[1] for event in self.desktop.events if event[0] == 'send'], ['one'])

    def test_interrupted_turn_pauses_following_work(self):
        self.submit('one')
        self.submit('two')
        self.desktop.outcome = 'interrupted'
        self.coordinator().run_ready('one')
        self.desktop.sleep(2)
        before = list(self.desktop.events)
        with self.assertRaisesRegex(RuntimeError, 'deliberately paused'):
            self.coordinator().run_ready('one')
        self.assertEqual(self.desktop.events, before)
        self.assertEqual(self.journal('one')['turnStatus'], 'interrupted')
        self.assertTrue(self.coordinator().store.paused())

    def test_unconfirmed_external_change_requires_attention(self):
        self.submit('one')
        self.coordinator().run_ready('one')
        self.desktop.model = ('gpt-6.2-sol', 'medium')
        self.desktop.now += 2
        before = list(self.desktop.events)
        with self.assertRaisesRegex(RuntimeError, 'outside the panel'):
            self.coordinator().run_ready('one')
        self.assertEqual(self.desktop.events, before)
        self.assertEqual(self.journal('one')['phase'], 'needs_attention')

    def test_restores_prior_manual_profile_after_action(self):
        with self.database.transaction() as tx:
            tx.save_chat(THREAD, 'manual-mode', dict(SOL, revision='old'))
        self.submit('one')
        self.drain()
        self.assertEqual(self.desktop.events[-1], ('restore', ('gpt-6.2-sol', 'medium')))
        self.assertEqual(self.journal('one')['phase'], 'completed')

    def test_version_one_upgrade_preserves_existing_records(self):
        self.submit('one')
        with sqlite3.connect(self.database.path) as conn:
            conn.execute('DROP TABLE execution_sessions')
            conn.execute('PRAGMA user_version=1')
        self.database.upgrade_sessions()
        self.database.upgrade_sessions()
        with self.database.snapshot() as tx:
            self.assertEqual(tx.work_keys(), ['one'])
            self.assertIsNone(tx.active_session(THREAD))


def exercise_result_phases(events):
    return [event[0] for event in events]
