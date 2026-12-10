"""Restartable queue coordinator. Each step commits before a new effect."""
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional

from panel.modules.shared.interrupts import RuntimeStopping
from panel.modules.execution.application.execution_ports import DeliveryConfirmed, DesktopControl, DesktopObservation, MessageDelivery, PreparedProfile
from panel.modules.execution.application.storage import EffectKind, QueueEffect, ReplacedEffectSession, StaleExternalEffect
from panel.modules.execution.application.step_store import DeliveryEvidence, QueueSession, StepStore
from panel.modules.execution.domain.execution import BASELINE, TURN_FINISHED, ChatRef, ExecutionSession, PauseState, ApplicationIntent, RestorationIntent, SessionPhase, DeliveryPhase
from panel.modules.execution.domain.execution import can_join_group, can_resume_group, group_is_finished
from panel.modules.execution.domain.state import ATTENTION, MISSING_RECEIPT_ERROR, TERMINAL, WAITING


class StepDisposition(Enum):
    READY = 'ready'
    WAIT = 'wait'
    SETTLED = 'settled'
    NEEDS_RECONCILIATION = 'needs_reconciliation'


@dataclass(frozen=True)
class QueueAdvance:
    disposition: StepDisposition
    not_before: Optional[float] = None
    error: Optional[Exception] = None


# These members do not require the group to retain its model. Unknown members
# remain eligible for the read-only reconciliation cycle.
DETACHED = {DeliveryPhase.CANCELLED, DeliveryPhase.OUTCOME_UNKNOWN}


class QueueCoordinator:
    def __init__(self, thread, control: DesktopControl, observer: DesktopObservation,
                 store: StepStore, delivery: MessageDelivery, navigation, clock, stopping=None):
        self.thread = thread
        self.control, self.observer, self.store = control, observer, store
        self.delivery, self.navigation, self.clock = delivery, navigation, clock
        self.stopping = stopping or (lambda: False)

    def run_ready(self, anchor):
        """Run ready steps and return on a durable wait or completion."""
        while not self.stopping():
            outcome = self.advance_one(anchor)
            if outcome.error is not None:
                raise outcome.error
            if outcome.disposition is not StepDisposition.READY:
                return

    def advance_one(self, anchor) -> QueueAdvance:
        """Advance persisted work once, including transitions that need no external effect."""
        session = self.store.session()
        if session is None:
            pending = self.store.pending()
            if not pending or pending[0].status != WAITING:
                return QueueAdvance(StepDisposition.SETTLED)
            self.store.commit(QueueSession(anchor, self.store.manual_mode(), restore_required=False))
            return QueueAdvance(StepDisposition.READY)
        if session.not_before > self.clock.time():
            return QueueAdvance(StepDisposition.WAIT, not_before=session.not_before)
        try:
            if not self.advance(session):
                return QueueAdvance(StepDisposition.READY)
        except (RuntimeStopping, ReplacedEffectSession):
            return QueueAdvance(StepDisposition.WAIT)
        except Exception as error:
            self.fail(self.store.session() or session, error)
            return QueueAdvance(StepDisposition.NEEDS_RECONCILIATION, error=error)
        current = self.store.session()
        if current is None:
            return QueueAdvance(StepDisposition.SETTLED)
        return QueueAdvance(StepDisposition.WAIT, not_before=current.not_before)

    def advance(self, session):
        self.require_unpaused()
        if session.phase == SessionPhase.DELIVER:
            # This step is only visible after a crash. An accepted CLI call may
            # have lost its receipt, so never re-enter the sending branch.
            raise RuntimeError(MISSING_RECEIPT_ERROR)
        if self.store.cancelling():
            now = self.clock.time()
            deadline = session.cancellation_deadline or now + 90
            if now > deadline:
                raise TimeoutError('Cancellation needs attention; automatic queue processing stopped')
            self.store.commit(replace(session, not_before=now + .25, cancellation_deadline=deadline))
            return True
        session = replace(session, not_before=0, cancellation_deadline=None)
        return {
            SessionPhase.SELECT: self.select, SessionPhase.APPLYING: self.verify_application,
            SessionPhase.FEED: self.feed, SessionPhase.OBSERVE: self.observe,
            SessionPhase.RESTORE: self.restore, SessionPhase.RESTORING: self.verify_restoration,
        }[session.phase](session)

    def require_unpaused(self):
        if self.store.paused():
            raise RuntimeError('Queue deliberately paused; automatic Resume is disabled')

    def effective(self, session, manual):
        return ExecutionSession(session.initial_manual).effective(session.config, manual)

    def verify_settings(self, session, manual):
        if not session.config.change_model:
            return session.config
        effective = self.effective(session, manual)
        if self.observer.profile(self.thread) != effective.nominal_profile:
            raise RuntimeError('Chat model changed outside the panel during Desktop queue execution')
        return effective

    def check_effect(self, session, effect):
        if self.stopping():
            raise RuntimeStopping()
        self.store.check_effect(session, effect)

    def select(self, session):
        pending = self.store.pending()
        if not pending or pending[0].status != WAITING:
            self.store.commit(replace(session, phase=SessionPhase.DONE))
            return True
        entry = pending[0]
        config = entry.config
        if config is None:
            config = self.control.default_selection()
            self.store.store_profile(entry.key, config)

        session = replace(session, config=config, members=(), resumed=(), missing_since={})
        if not config.change_model:
            self.application_confirmed(session)
            return
        with self.navigation():
            context = self.store.effect_context()
            effect = QueueEffect(EffectKind.APPLY_PROFILE, context)
            effective = self.effective(session, context.manual)
            prepared = self.control.prepare_profile(effective)
            self.control.open_chat()
            self.require_unpaused()
            if self.store.cancelling():
                raise RuntimeError('Cancellation requested during navigation')
            session = self.store.commit(
                replace(session, phase=SessionPhase.APPLYING, profile_intent=ApplicationIntent(effective), restore_required=True),
                effect=effect,
            )
            self.check_effect(session, effect)
            self.control.apply_profile(prepared)
            self.control.wait_profile(prepared.profile)
        self.application_confirmed(session)

    def application_confirmed(self, session):
        self.store.commit(replace(session, phase=SessionPhase.FEED, deadline=self.clock.time() + 3600, profile_intent=None))

    def verify_application(self, session):
        with self.navigation():
            self.require_unpaused()
            # A newer explicit preference may supersede the interrupted profile change.
            if self.observer.profile(self.thread) != self.effective(session, self.store.manual_mode()).nominal_profile:
                raise RuntimeError('Profile change interrupted before confirmation')
            self.application_confirmed(session)

    def feed(self, session):
        with self.navigation():
            context = self.store.effect_context()
            effective = self.verify_settings(session, context.manual)
            prepared = (self.control.prepare_profile(effective) if session.config.change_model
                        else PreparedProfile(self.observer.profile(self.thread), None))
        self.require_unpaused()
        for entry in self.store.pending():
            if entry.key in session.members:
                continue
            if not can_join_group(entry.status, entry.config, session.config):
                break
            self.send_one(session, entry, prepared, context)
            return
        self.store.commit(replace(session, phase=SessionPhase.OBSERVE))

    def send_one(self, session, entry, prepared, context):
        key = entry.key
        if entry.prompt is None:
            raise KeyError('prompt')
        envelope = self.delivery.prepare(key, entry.prompt)
        journal = DeliveryEvidence(
            DeliveryPhase.PREPARED, prompt=envelope.prompt, checkpoint=self.observer.history_checkpoint(self.thread),
            marker=envelope.marker, target=prepared.profile.settings, profile_binding=prepared.binding, restore_target=BASELINE if session.restore_required else None,
        )
        # This transaction gives recovery both the member and its delivery intent.
        effect = QueueEffect(EffectKind.SEND_MESSAGE, context, request_id=key)
        session = self.store.commit(session.prepare_delivery(key), deliveries={key: journal}, effect=effect)
        self.verify_settings(session, context.manual)
        self.check_effect(session, effect)
        outcome = self.delivery.send(self.thread, envelope)
        if not isinstance(outcome, DeliveryConfirmed):
            raise outcome.error
        self.store.commit(session.accept_receipt(),
                          deliveries={key: replace(journal, phase=DeliveryPhase.QUEUED, queue_id=outcome.queue_id)})

    def observe(self, session):
        queue_ids, running = self.observer.queued(self.thread), self.observer.active(self.thread)
        members = self.store.journals(session.members)
        changes, missing = {}, dict(session.missing_since)
        finished = True
        now = self.clock.time()
        for key, journal in members.items():
            if journal.phase in DETACHED:
                continue
            match = self.observer.match_history(self.thread, journal.prompt, journal.checkpoint)
            if match.ambiguous:
                raise RuntimeError('Duplicate matching turns; manual reconciliation required')
            turn = match.unique_turn_id
            outcome = self.observer.observe_status(self.thread, turn).status if turn is not None else None
            if outcome == 'interrupted':
                pause = PauseState(ChatRef(self.thread), 'Turn interrupted; explicit continuation required', now, turn)
                changes[key] = journal.observed(turn, outcome)
                self.store.commit(session, deliveries=changes, pause=pause)
                self.require_unpaused()
            if outcome in TURN_FINISHED:
                if journal.turn_status != outcome:
                    changes[key] = journal.observed(turn, outcome)
                continue
            if outcome == 'inProgress' and journal.phase != DeliveryPhase.RUNNING:
                changes[key] = journal.observed(turn, outcome)
            queue_id = journal.queue_id
            if outcome != 'inProgress' and queue_id not in queue_ids:
                if now - missing.setdefault(queue_id, now) > 10:
                    changes[key] = replace(journal, phase=DeliveryPhase.OUTCOME_UNKNOWN)
                    missing.pop(queue_id, None)
                    continue
            else:
                missing.pop(queue_id, None)
            finished = False

        if group_is_finished(finished, queue_ids, running):
            for key, old in members.items():
                journal = changes.get(key, old)
                if journal.phase not in DETACHED:
                    changes[key] = journal.settled()
            pending = self.store.pending()
            next_group = next((row for row in pending if row.key not in members), None)
            phase = SessionPhase.SELECT if next_group and next_group.status == WAITING else SessionPhase.RESTORE
            self.store.commit(replace(session, phase=phase, members=(),
                                      completed=session.completed + session.members), deliveries=changes)
            return

        signature = tuple(sorted(queue_ids))
        own_ids = {journal.queue_id for journal in members.values()}
        session = replace(session, missing_since=missing)
        if can_resume_group(queue_ids, own_ids, running, signature in session.resumed):
            session, changes = self.resume_if_current(session, changes, signature)
        if self.clock.time() > session.deadline:
            self.store.commit(session, deliveries=changes)
            raise TimeoutError('Desktop queue completion remains unknown after one hour')
        self.store.commit(replace(session, phase=SessionPhase.FEED, not_before=self.clock.time() + 2),
                          deliveries=changes)
        return True

    def resume_if_current(self, session, changes, signature):
        with self.navigation():
            context = self.store.effect_context()
            effect = QueueEffect(EffectKind.RESUME_QUEUE, context, queue_signature=signature)
            self.control.open_chat()
            try:
                session = self.store.commit(replace(session, resumed=session.resumed + (signature,)),
                                            deliveries=changes, effect=effect)
            except StaleExternalEffect:
                self.require_unpaused()
                return session, changes
            if (not self.observer.active(self.thread)
                    and tuple(sorted(self.observer.queued(self.thread))) == signature):
                self.require_unpaused()
                try:
                    self.check_effect(session, effect)
                except StaleExternalEffect:
                    return session, {}
                self.control.resume_queue()
            return session, {}

    def check_restore_allowed(self):
        self.require_unpaused()
        if self.store.cancelling():
            raise RuntimeError('Cancellation requested before restoration')
        if self.observer.active(self.thread) or self.observer.queued(self.thread):
            raise RuntimeError('New Desktop activity prevents restoring Medium')

    def restore(self, session):
        if not session.restore_required:
            # A current-settings-only session never owns the Desktop profile.
            self.complete(session, None)
            return True
        with self.navigation():
            context = self.store.effect_context()
            effect = QueueEffect(EffectKind.RESTORE_PROFILE, context)
            self.control.open_chat()
            self.check_restore_allowed()
            self.verify_settings(session, context.manual)
            intent = RestorationIntent.for_preference(context.manual)
            if self.observer.profile(self.thread) != intent.target:
                session = self.store.commit(
                    replace(session, phase=SessionPhase.RESTORING, profile_intent=intent),
                    effect=effect,
                )
                self.check_restore_allowed()
                self.verify_settings(session, context.manual)
                self.check_effect(session, effect)
                self.control.restore_profile(context.manual)
                self.control.wait_profile(intent.target)
            self.complete(session, intent)
        return True

    def verify_restoration(self, session):
        with self.navigation():
            self.check_restore_allowed()
            manual = self.store.manual_mode()
            intent = session.profile_intent
            if manual != intent.manual:
                # Preserve a newer confirmed manual setting rather than restoring over it.
                intent = RestorationIntent.for_preference(manual)
            if self.observer.profile(self.thread) != intent.target:
                raise RuntimeError('Profile restoration interrupted before confirmation')
            self.complete(session, intent)
        return True

    def complete(self, session, intent):
        changes = {
            key: journal.settled(restoration=intent)
            for key, journal in self.store.journals(session.completed).items()
            if journal.phase not in DETACHED
        }
        self.store.commit(replace(session, phase=SessionPhase.DONE, profile_intent=None), deliveries=changes)

    def fail(self, session, error):
        changes = {}
        update = None
        if not session.members and session.phase in (SessionPhase.SELECT, SessionPhase.APPLYING, SessionPhase.FEED):
            pending = self.store.pending()
            if pending and pending[0].status == WAITING:
                update = (pending[0].key, str(error))
        for key, journal in self.store.journals(session.members + session.completed).items():
            if journal.phase in DETACHED:
                continue
            failed = journal.failed(error)
            if failed is not None:
                changes[key] = failed
        self.store.commit(replace(session, phase=SessionPhase.HALTED), deliveries=changes, unsent_error=update)
