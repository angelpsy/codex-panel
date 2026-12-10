"""Read old JSON into the execution model without discarding legacy evidence."""
from copy import deepcopy
from dataclasses import dataclass

from panel.modules.execution.application.storage import RecoveryState, RemovalCandidate
from panel.modules.execution.domain.cancellation import CancellationOperation, CancellationTarget
from panel.modules.execution.application.step_store import DeliveryEvidence

from panel.modules.execution.domain.execution import (ActionRequest, ActionSnapshot, ChatRef, ExecutionProfile,
                              ApplicationIntent, DeliveryPhase, ProfileSelection, QueueSession,
                              RestorationIntent, SessionPhase, TurnOutcome)


@dataclass(frozen=True)
class LegacyActionBinding:
    """Opaque catalog fields retained verbatim with accepted requests."""
    fields: dict


class LegacyRequestCodec:
    @staticmethod
    def decode(record):
        action = record.get('action', {})
        execution = action.get('execution')
        profile = ExecutionProfile(execution['model'], execution['effort']) if execution else None
        return ActionRequest(
            record['requestId'], ChatRef(record['threadId']),
            ActionSnapshot(record.get('actionId', action.get('id', '')),
                           record.get('prompt', ''), profile, record.get('actionDigest')),
            record['status'], record.get('createdAt'), record.get('changeModel', True),
        )

    @staticmethod
    def encode(request, original):
        record = deepcopy(original)
        record.update(requestId=request.request_id, threadId=request.chat.id, status=request.status)
        if not request.change_model or 'changeModel' in record:
            record['changeModel'] = request.change_model
        if 'prompt' in record or request.snapshot.prompt:
            record['prompt'] = request.snapshot.prompt
        if 'actionId' in record:
            record['actionId'] = request.snapshot.action_id
        if request.created_at is not None:
            record['createdAt'] = request.created_at
        if request.snapshot.content_digest is not None:
            record['actionDigest'] = request.snapshot.content_digest
        if request.snapshot.profile is not None:
            execution = record.setdefault('action', {}).setdefault('execution', {})
            execution.update(model=request.snapshot.profile.model, effort=request.snapshot.profile.effort)
        return record


class LegacyRecoveryCodec:
    optional_fields = {
        'desktop_status': 'desktopStatus', 'observed_turn_id': 'desktopTurnId',
        'absent_since': 'queueAbsentSince',
    }

    @classmethod
    def decode(cls, key, record):
        absent = record.get('removalCandidate')
        candidate = RemovalCandidate(tuple(absent['checkpoint']), absent['since']) if absent else None
        values = {field: record.get(wire) for field, wire in cls.optional_fields.items()}
        return RecoveryState(key, record['threadId'], record['status'], record.get('error'),
                             removal_candidate=candidate, **values)

    @classmethod
    def encode(cls, state, original):
        record = dict(original)
        record['status'] = state.status
        if state.error is not None or 'error' in original or state.status != original['status']:
            record['error'] = state.error
        for field, wire in cls.optional_fields.items():
            value = getattr(state, field)
            if value is None:
                record.pop(wire, None)
            else:
                record[wire] = value
        if state.removal_candidate is None:
            record.pop('removalCandidate', None)
        else:
            candidate = state.removal_candidate
            record['removalCandidate'] = {'checkpoint': list(candidate.checkpoint), 'since': candidate.since}
        return record


class LegacyDeliveryCodec:
    fields = {
        'phase': 'phase', 'prompt': 'prompt', 'checkpoint': 'afterOrdinal',
        'marker': 'cancelMarker', 'target': 'target', 'profile_binding': 'targetUI',
        'restore_target': 'restoreTarget', 'queue_id': 'queueId', 'turn_id': 'turnId',
        'turn_status': 'turnStatus', 'cancel_reason': 'cancelReason',
        'manual_preserved': 'manualModePreserved', 'restoration_error': 'restorationError',
        'error': 'error', 'stopped_at_phase': 'stoppedAtPhase', 'reconciled_at': 'reconciledAt',
    }

    @classmethod
    def decode(cls, record):
        fields = {name: record[key] for name, key in cls.fields.items() if key in record}
        if fields.get('profile_binding') is not None:
            fields['profile_binding'] = PresetBinding(fields['profile_binding'])
        for name in ('target', 'restore_target'):
            if fields.get(name) is not None:
                fields[name] = tuple(fields[name])
        for name, enum in (('phase', DeliveryPhase), ('stopped_at_phase', DeliveryPhase),
                           ('turn_status', TurnOutcome)):
            if name in fields:
                fields[name] = known_value(enum, fields[name])
        fields.setdefault('phase', None)
        return DeliveryEvidence(**fields)

    @classmethod
    def encode(cls, evidence, original, thread, key):
        record = dict(original) if original is not None else {
            'threadId': thread, 'requestId': key, 'batchMode': True,
            'afterOrdinal': evidence.checkpoint,
        }
        for name, field in cls.fields.items():
            value = getattr(evidence, name)
            if isinstance(value, PresetBinding):
                value = value.values
            if value is not None:
                record[field] = list(value) if name in ('target', 'restore_target') else value
        return record


@dataclass(frozen=True)
class StoredProfileBinding:
    values: object

    def __bool__(self):
        return bool(self.values)


class LegacyProfileCodec:
    @staticmethod
    def decode(config):
        if config is None:
            return None
        profile = (ExecutionProfile(config['model'], config['effort'])
                   if isinstance(config, dict) and 'model' in config and 'effort' in config else None)
        return ProfileSelection(profile, StoredProfileBinding(deepcopy(config)),
                                config.get("changeModel", True) if isinstance(config, dict) else True)

    @staticmethod
    def encode(selection):
        return deepcopy(selection.compatibility.values) if selection is not None else None


def known_value(enum, value):
    try:
        return enum(value)
    except ValueError:
        return value


class LegacySessionCodec:
    @staticmethod
    def decode(record):
        payload = dict(record)
        payload['phase'] = known_value(SessionPhase, payload['phase'])
        for field in ('config', 'initial_manual'):
            payload[field] = LegacyProfileCodec.decode(payload.get(field))
        for field in ('members', 'completed'):
            payload[field] = tuple(payload[field])
        payload['resumed'] = tuple(tuple(signature) for signature in payload['resumed'])
        intent = payload.get('profile_intent')
        if intent is not None:
            if payload['phase'] == SessionPhase.RESTORING:
                intent = RestorationIntent(ExecutionProfile(*intent['target']),
                                           LegacyProfileCodec.decode(intent['manual']))
            else:
                intent = ApplicationIntent(LegacyProfileCodec.decode(intent))
        payload['profile_intent'] = intent
        return QueueSession(**payload)

    @staticmethod
    def encode(session):
        payload = vars(session).copy()
        if session.effect_generation is None:
            payload.pop('effect_generation')
        for field in ('config', 'initial_manual'):
            payload[field] = LegacyProfileCodec.encode(payload[field])
        intent = session.profile_intent
        if isinstance(intent, RestorationIntent):
            payload['profile_intent'] = {'target': list(intent.target.settings),
                                         'manual': LegacyProfileCodec.encode(intent.manual)}
        elif isinstance(intent, ApplicationIntent):
            payload['profile_intent'] = LegacyProfileCodec.encode(intent.selection)
        return payload


@dataclass(frozen=True)
class PresetBinding:
    values: dict


class LegacyCancellationCodec:
    fields = {
        'request_id': 'requestId', 'thread': 'threadId', 'operation_id': 'operationId',
        'kind': 'kind', 'expected': 'expected', 'status': 'status', 'created_at': 'createdAt',
        'ui_title': 'uiTitle', 'expires_at': 'expiresAt', 'finished_at': 'finishedAt', 'error': 'error',
    }

    @classmethod
    def decode(cls, record):
        fields = {name: record[key] for name, key in cls.fields.items() if key in record}
        if fields.get('expected') is not None:
            value = fields['expected']
            # A read-only legacy guard must reject fields it cannot match.
            if not isinstance(value, dict) or value.keys() - {'kind', 'queueId', 'turnId', 'turnStatus'}:
                fields['expected'] = None
            else:
                fields['expected'] = CancellationTarget(value.get('kind', ''), value.get('queueId'),
                                                        value.get('turnId'), value.get('turnStatus'))
        return CancellationOperation(**fields)

    @classmethod
    def encode(cls, operation, previous=None):
        result = dict(previous or {})
        for name, key in cls.fields.items():
            value = getattr(operation, name)
            if isinstance(value, CancellationTarget):
                target = dict(result.get(key) or {})
                target['kind'] = value.kind
                for field, item in (('queueId', value.queue_id), ('turnId', value.turn_id),
                                    ('turnStatus', value.turn_status)):
                    if item is not None:
                        target[field] = item
                value = target
            if value is not None or (name == 'error' and operation.finished_at is not None):
                result[key] = value
        return result

    @staticmethod
    def pause(value):
        return {'threadId': value.thread, 'requestId': value.request_id,
                'reason': 'Пользователь запросил остановку; автоматический Resume запрещён',
                'time': value.created_at}
