"""SQLite implementations of the panel's execution and storage ports."""
from contextlib import contextmanager
from dataclasses import asdict, replace
import fcntl
import hashlib
import secrets

from panel.adapters.outbound.legacy_records import (LegacyActionBinding, LegacyCancellationCodec, LegacyDeliveryCodec, LegacyProfileCodec,
                                                    LegacyRecoveryCodec, LegacyRequestCodec, LegacySessionCodec)
from panel.adapters.outbound.run_records import CapturedRuns
from panel.adapters.outbound.sqlite_effects import effect_context, require_current_effect
from panel.adapters.outbound.queue_admin import QueueLeases
from panel.modules.execution.application.step_store import QueueEntry
from panel.modules.execution.application.storage import (CancellationConfirmation, EffectKind, QueueEffect, RecoveryState, ReplacedEffectSession,
                                                          RequestIdentity, StaleExternalEffect, StorageConflict)
from panel.modules.execution.domain.cancellation import CancellationBarrier, CancellationOperation
from panel.modules.shared.errors import RequestConflict, RequestNotFound
from panel.modules.execution.domain.execution import DeliveryEvidence, DeliveryPhase
from panel.modules.execution.domain.state import ATTENTION, OUTCOME_UNKNOWN, WAITING
from panel.adapters.outbound.recovery_files import available
from panel.adapters.outbound.runtime_store import WorkLeases


class SQLiteRecords:
    def __init__(self, database, data):
        self.database, self.data = database, data
        self.leases = WorkLeases(data)

    def capture(self):
        with self.database.snapshot() as tx:
            rows, pins, paused, active, cancelling = tx.panel_rows()
        revision = hashlib.sha256(repr((rows, pins, paused, active, cancelling)).encode()).hexdigest()
        return CapturedRuns(rows, pins, paused, revision, active=active, cancelling=cancelling)

    def request(self, key):
        with self.database.snapshot() as tx:
            record = tx.request(key)
        if record is None:
            raise RequestNotFound(key)
        return record

    def delivery(self, key):
        with self.database.snapshot() as tx:
            return tx.delivery(key)

    def cancellation(self, key):
        with self.database.snapshot() as tx:
            return tx.cancellation(key)

    def chat(self, thread, kind):
        with self.database.snapshot() as tx:
            return tx.chat(thread, kind)

    def paused(self, thread):
        return self.chat(thread, 'paused') is not None

    def keys(self):
        with self.database.snapshot() as tx:
            return tx.recent_keys()

    def requests(self):
        with self.database.snapshot() as tx:
            return tx.request_keys()

    def pending(self, thread=None, *, for_execution=False):
        with self.database.snapshot() as tx:
            return tx.pending(thread, for_execution=for_execution)

    def identity(self, key):
        with self.database.snapshot() as tx:
            request = tx.request(key)
        return RequestIdentity(request['threadId'], request['actionId'], request.get('changeModel', True)) if request is not None else None

    def prompt(self, key):
        return self.request(key).get('prompt', '')

    def create_request(self, value, binding: LegacyActionBinding, title):
        original = dict(action=binding.fields, chatTitle=title, actionId=value.snapshot.action_id,
                        prompt=value.snapshot.prompt)
        try:
            with self.database.transaction() as tx:
                return tx.admit(LegacyRequestCodec.encode(value, original))
        except StorageConflict as error:
            raise RequestConflict(str(error)) from error

    def unsent(self, key):
        with self.database.snapshot() as tx:
            return tx.is_unsent(key)

    def mark_unsent_attention(self, key, error):
        with self.database.transaction() as tx:
            if tx.is_unsent(key):
                tx.update_request(key, dict(tx.request(key), status='needs_attention', error=error))

    def recovery_state(self, key):
        return LegacyRecoveryCodec.decode(key, self.request(key))

    def evidence(self, key):
        journal = self.delivery(key)
        return LegacyDeliveryCodec.decode(journal) if journal is not None else None

    def write_recovery(self, state: RecoveryState):
        with self.database.transaction() as tx:
            record = tx.request(state.request_id)
            tx.update_request(state.request_id, LegacyRecoveryCodec.encode(state, record))

    def save_evidence(self, state: RecoveryState, evidence: DeliveryEvidence):
        key = state.request_id
        with self.database.transaction() as tx:
            record = LegacyRecoveryCodec.encode(state, tx.request(key))
            journal = LegacyDeliveryCodec.encode(evidence, tx.delivery(key), state.thread, key)
            journal['error'] = evidence.error
            tx.record_delivery(key, tx.request_revision(key), journal, summary=record)

    def cancel_operation(self, key):
        operation = self.cancellation(key)
        return LegacyCancellationCodec.decode(operation) if operation is not None else None

    def active_session(self, thread):
        with self.database.snapshot() as tx:
            return tx.active_session(thread)

    def due_sessions(self, now):
        with self.database.snapshot() as tx:
            return tx.due_sessions(now)

    def thread_available(self, thread):
        return self.leases.scheduling(thread)

    def worker_available(self, key):
        self.leases.prepare_worker(key)
        return self.leases.worker(key)

    def cancellation_available(self, thread):
        return available(self.data / f'cancel-{thread}.lock')

    def backup(self, key):
        with self.database.transaction() as tx:
            name = 'before-desktop-reconcile:' + key
            if tx.metadata(name) is None:
                tx.save_metadata(name, {'request': tx.request(key), 'journal': tx.delivery(key)})

    def abandon_cancellation(self, operation: CancellationOperation):
        key = operation.request_id
        with self.database.transaction() as tx:
            value = LegacyCancellationCodec.encode(operation, tx.cancellation(key))
            tx.abandon_cancellation(key, operation.thread, value)

    def pins(self):
        with self.database.snapshot() as tx:
            return tx.metadata('pins') or []

    def token(self):
        with self.database.transaction() as tx:
            token = tx.metadata('bearer')
            if not token:
                token = secrets.token_urlsafe(32)
                tx.save_metadata('bearer', token)
            return token


class SQLiteStepStore:
    def __init__(self, records, thread):
        self.records, self.thread = records, thread

    def pending(self):
        return [QueueEntry(key, state['status'], state.get('prompt'),
                           LegacyProfileCodec.decode(dict(state.get('action', {}).get('execution') or {}, changeModel=False))
                           if not state.get('changeModel', True) else
                           LegacyProfileCodec.decode(state.get('action', {}).get('execution')))
                for key, state in self.records.pending(self.thread, for_execution=True) if state['status'] != OUTCOME_UNKNOWN]
    def manual_mode(self): return LegacyProfileCodec.decode(self.records.chat(self.thread, 'manual-mode'))
    def paused(self): return self.records.paused(self.thread)
    def cancelling(self): return self.records.chat(self.thread, 'cancel') is not None

    def store_profile(self, key, config):
        with self.records.database.transaction() as tx:
            request = tx.request(key)
            request.setdefault('action', {})['execution'] = LegacyProfileCodec.encode(config)
            tx.update_request(key, request)

    def session(self):
        payload = self.records.active_session(self.thread)
        if payload is None:
            return None
        return LegacySessionCodec.decode(payload)

    def journals(self, keys):
        with self.records.database.snapshot() as tx:
            journals = {}
            for key in keys:
                if (tx.cancellation(key) or {}).get('status') == 'deleted':
                    journals[key] = DeliveryEvidence(DeliveryPhase.CANCELLED)
                else:
                    journals[key] = LegacyDeliveryCodec.decode(tx.delivery(key))
            return journals

    def effect_context(self):
        with self.records.database.snapshot() as tx:
            return effect_context(tx, self.thread)

    def check_effect(self, session, effect: QueueEffect):
        with self.records.database.snapshot() as tx:
            current = self.require_effect_session(tx, session)
            if current['phase'] != effect.prepared_phase:
                raise ReplacedEffectSession('Подготовленный этап больше не активен')
            if current.get('effect_generation') != effect.context.generation:
                raise StaleExternalEffect(effect.kind)
            require_current_effect(tx, self.thread, effect.kind, effect.context)
            if effect.kind is EffectKind.SEND_MESSAGE:
                key = effect.request_id
                journal = tx.delivery(key) or {}
                if (key not in current['members'] or journal.get('phase') != DeliveryPhase.PREPARED
                        or journal.get('requestId') != key or journal.get('threadId') != self.thread):
                    raise StaleExternalEffect(effect.kind)
            elif effect.kind is EffectKind.RESUME_QUEUE:
                if list(effect.queue_signature) not in current['resumed']:
                    raise StaleExternalEffect(effect.kind)
            elif (session.profile_intent is None
                  or current['profile_intent'] != LegacySessionCodec.encode(session)['profile_intent']):
                raise StaleExternalEffect(effect.kind)

    def require_effect_session(self, tx, session):
        current = tx.active_session(self.thread)
        if current is None or current['revision'] != session.revision or current['anchor'] != session.anchor:
            raise ReplacedEffectSession('Сессия очереди изменилась')
        return current

    def commit(self, session, *, deliveries=None, unsent_error=None, pause=None, effect=None):
        with self.records.database.transaction() as tx:
            if effect is not None:
                self.require_effect_session(tx, session)
                if session.phase != effect.prepared_phase:
                    raise StaleExternalEffect(effect.kind)
                require_current_effect(tx, self.thread, effect.kind, effect.context)
            generation = effect.context.generation if effect is not None else None
            session = replace(session, effect_generation=generation)
            revision = tx.save_session(self.thread, session.revision, LegacySessionCodec.encode(session))
            if unsent_error is not None:
                key, error = unsent_error
                if tx.is_unsent(key):
                    tx.update_request(key, dict(tx.request(key), status=ATTENTION, error=error))
            if pause is not None:
                tx.save_chat(self.thread, 'paused', dict(threadId=self.thread, reason=pause.reason,
                                                        time=pause.time, turnId=pause.turn_id))
            for key, evidence in (deliveries or {}).items():
                journal = LegacyDeliveryCodec.encode(evidence, tx.delivery(key), self.thread, key)
                request_revision = tx.request_revision(key)
                if journal['phase'] == 'enqueueing':
                    tx.prepare_delivery(key, request_revision, journal)
                else:
                    tx.record_delivery(key, request_revision, journal)
        return replace(session, revision=revision)


class SQLiteQueueAdministration(QueueLeases):
    """Use the existing process locks with SQLite as the source of state."""
    def __init__(self, records):
        super().__init__(records.data)
        self.records = records

    def unsent(self, thread):
        with self.records.database.snapshot() as tx:
            return [key for key, _ in tx.pending(thread) if tx.is_unsent(key)]

    def cancel_unsent(self, key):
        with self.records.database.transaction() as tx:
            if not tx.is_unsent(key):
                raise RequestConflict('Запрос уже отправляется')
            tx.update_request(key, dict(tx.request(key), status='cancelled', error=None,
                                        cancelReason='Removed from panel queue by user'))

    def cancelling(self, thread):
        return self.records.chat(thread, 'cancel') is not None

    def has_waiting(self, thread):
        return any(state['status'] == WAITING for _, state in self.records.pending(thread))

    def paused(self, thread):
        return self.records.paused(thread)

    def remove_pause(self, thread):
        with self.records.database.transaction() as tx:
            tx.remove_chat(thread, 'paused')


class SQLiteCancellation:
    def __init__(self, records):
        self.records = records

    def request(self, key): return self.records.request(key)
    def journal(self, key): return self.records.delivery(key)
    def operation(self, key): return self.records.cancellation(key)
    def thread(self, key): return self.request(key)['threadId']

    def load_operation(self, key):
        return self.records.cancel_operation(key)

    def barrier(self, thread):
        value = self.records.chat(thread, 'cancel')
        return CancellationBarrier(value.get('requestId'), value.get('operationId')) if value else None

    @contextmanager
    def lease(self, thread, blocking=False):
        with (self.records.data / f'cancel-{thread}.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            yield

    def confirmation(self, thread, operation_id):
        with self.records.database.snapshot() as tx:
            value = tx.chat(thread, 'cancel-confirmation')
        if value and value['operation_id'] == operation_id:
            return CancellationConfirmation(**value)
        return None

    def save_confirmation(self, thread, progress: CancellationConfirmation):
        with self.records.database.transaction() as tx:
            tx.save_cancel_confirmation(thread, asdict(progress))

    def due_confirmations(self, now):
        with self.records.database.snapshot() as tx:
            return tx.due_cancel_confirmations(now)

    def begin(self, operation: CancellationOperation):
        record = LegacyCancellationCodec.encode(operation)
        with self.records.database.transaction() as tx:
            tx.begin_cancellation(record)

    def prepare(self, operation, pause):
        with self.records.database.transaction() as tx:
            record = LegacyCancellationCodec.encode(operation, tx.cancellation(operation.request_id))
            tx.prepare_cancellation(record, LegacyCancellationCodec.pause(pause) if pause is not None else None)

    def finish(self, operation):
        with self.records.database.transaction() as tx:
            tx.finish_cancellation(LegacyCancellationCodec.encode(operation, tx.cancellation(operation.request_id)))
