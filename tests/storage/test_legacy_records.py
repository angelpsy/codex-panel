import unittest
from dataclasses import replace

from panel.adapters.outbound.legacy_records import LegacyCancellationCodec, LegacyDeliveryCodec, LegacyRecoveryCodec, LegacyRequestCodec
from panel.modules.execution.domain.cancellation import CancellationTarget
from panel.modules.execution.domain.execution import ExecutionProfile


class LegacyRequestCodecTests(unittest.TestCase):
    def test_round_trip_keeps_legacy_bindings_and_unknown_state(self):
        original = {
            'requestId': 'request', 'threadId': 'chat', 'status': 'unrecognized',
            'prompt': 'Line 1\nLine 2', 'action': {'id': 'review', 'execution': {
                'model': 'astra', 'effort': 'medium', 'ui': {'level': 2}}},
            'extraEvidence': {'queueId': 'external'},
        }
        request = LegacyRequestCodec.decode(original)
        self.assertEqual(request.snapshot.profile, ExecutionProfile('astra', 'medium'))
        self.assertEqual(LegacyRequestCodec.encode(request, original), original)

    def test_delivery_transition_preserves_legacy_evidence(self):
        original = {
            'requestId': 'r', 'threadId': 't', 'phase': 'desktop_queued',
            'queueId': 'desktop-message', 'afterOrdinal': 17,
            'target': ['astra', 'medium'], 'batchMode': True,
            'legacyReceipt': {'provider': 'desktop'},
        }
        evidence = LegacyDeliveryCodec.decode(original)
        self.assertEqual(evidence.checkpoint, 17)
        self.assertEqual(evidence.target, ('astra', 'medium'))
        running = replace(evidence, phase='running', turn_id='turn')
        self.assertEqual(LegacyDeliveryCodec.encode(running, original, 't', 'r'),
                         dict(original, phase='running', turnId='turn'))

    def test_old_request_without_execution_round_trips_without_default(self):
        original = {'requestId': 'r', 'threadId': 't', 'status': 'needs_attention'}
        request = LegacyRequestCodec.decode(original)
        self.assertIsNone(request.snapshot.profile)
        self.assertEqual(LegacyRequestCodec.encode(request, original), original)

    def test_recovery_snapshot_keeps_unknown_fields_and_old_checkpoint_representation(self):
        old = {'requestId': 'r', 'threadId': 't', 'status': 'outcome_unknown',
               'removalCandidate': {'checkpoint': [3, 4, 5, 6, 7, 8], 'since': 100},
               'queueAbsentSince': 95, 'legacy': {'audit': True}}
        state = LegacyRecoveryCodec.decode('r', old)
        self.assertEqual(state.removal_candidate.checkpoint, (3, 4, 5, 6, 7, 8))
        self.assertEqual(LegacyRecoveryCodec.encode(state, old), old)
        self.assertEqual(LegacyRecoveryCodec.encode(replace(state, absent_since=None), old),
                         {key: value for key, value in old.items() if key != 'queueAbsentSince'})

    def test_cancellation_codec_preserves_wire_fields_and_rejects_unknown_guard_target(self):
        old = {'operationId': 'op', 'requestId': 'r', 'threadId': 't', 'kind': 'stop',
               'status': 'working', 'createdAt': 100, 'expiresAt': 118, 'uiTitle': 'Chat',
               'expected': {'kind': 'running', 'turnId': 'turn'}, 'legacy': 'evidence'}
        op = LegacyCancellationCodec.decode(old)
        self.assertEqual(op.expected, CancellationTarget('running', turn_id='turn'))
        self.assertEqual(LegacyCancellationCodec.encode(op, old), old)
        unsupported = dict(old, expected=dict(old['expected'], futureGuard='different check'))
        self.assertIsNone(LegacyCancellationCodec.decode(unsupported).expected)


class LegacySessionTests(unittest.TestCase):
    def test_old_restoration_retains_manual_binding_and_revision(self):
        import json
        from panel.adapters.outbound.legacy_records import LegacySessionCodec
        from panel.modules.execution.domain.execution import SessionPhase

        manual = {'model': 'astra', 'effort': 'medium', 'revision': 'old',
                  'ui': {'level': 2}, 'legacy': True}
        old = dict(anchor='r', phase='restoring', revision=7, members=[], completed=['r'],
                   resumed=[], initial_manual=None, config=manual,
                   profile_intent={'target': ['astra', 'medium'], 'manual': manual})
        session = LegacySessionCodec.decode(old)
        self.assertIs(session.phase, SessionPhase.RESTORING)
        self.assertEqual(session.profile_intent.target.settings, ('astra', 'medium'))
        encoded = json.loads(json.dumps(LegacySessionCodec.encode(session)))
        self.assertEqual({key: encoded[key] for key in old}, old)

    def test_finished_turn_survives_failed_restoration(self):
        from panel.modules.execution.domain.execution import DeliveryEvidence, DeliveryPhase, TurnOutcome

        evidence = DeliveryEvidence(DeliveryPhase.QUEUED).observed('turn', 'completed')
        failure = evidence.failed(TimeoutError('profile not confirmed'))
        self.assertIs(failure.turn_status, TurnOutcome.COMPLETED)
        self.assertIs(failure.phase, DeliveryPhase.COMPLETED_GROUP)
        self.assertEqual(failure.restoration_error, 'profile not confirmed')
