"""Contracts exercised without launching Desktop or Hammerspoon."""
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from panel.adapters.outbound.desktop_observation import DesktopObservations
from panel.adapters.outbound.legacy_records import LegacyProfileCodec
from panel.adapters.outbound.queue import CliDelivery, DesktopControl
from panel.adapters.outbound.desktop import DesktopClient, DesktopError
from panel.modules.execution.application.execution_ports import DeliveryRejected, DeliveryUncertain
from panel.modules.execution.domain.execution import DeliveryEvidence, DeliveryPhase
from panel.modules.shared.profile import ExecutionProfile


class DesktopPortTests(unittest.TestCase):
    def test_cli_failures_do_not_expose_prompt_in_journal_or_exception_log(self):
        secret = 'SYNTHETIC_PRIVATE_PROMPT'
        delivery = CliDelivery('fixture-cli')
        envelope = delivery.prepare('request', secret)
        args = ['fixture-cli', 'queue', '--thread', 'chat', '--message', envelope.prompt]
        cases = (
            (subprocess.TimeoutExpired(args, 20, output=secret, stderr=secret), DeliveryUncertain),
            (subprocess.CalledProcessError(2, args, output=secret, stderr=secret), DeliveryUncertain),
            (OSError(secret), DeliveryUncertain),
            (UnicodeDecodeError('utf-8', secret.encode(), 0, 1, secret), DeliveryUncertain),
            (FileNotFoundError(secret), DeliveryRejected),
            (PermissionError(secret), DeliveryRejected),
            (subprocess.CompletedProcess(args, 7, secret, secret), DeliveryUncertain),
            (subprocess.CompletedProcess(args, 0, secret, secret), DeliveryUncertain),
        )
        for failure, expected in cases:
            with self.subTest(failure=type(failure).__name__), patch('panel.adapters.outbound.queue.subprocess.run') as command:
                if isinstance(failure, Exception):
                    command.side_effect = failure
                else:
                    command.return_value = failure
                outcome = delivery.send('chat', envelope)
                self.assertIsInstance(outcome, expected)
                journal = DeliveryEvidence(DeliveryPhase.PREPARED).failed(outcome.error)
                self.assertNotIn(secret, journal.error)
                with self.assertLogs('panel.runtime.services', level='ERROR') as recorded:
                    from panel.runtime.services import LOGGER
                    try:
                        raise outcome.error
                    except Exception:
                        LOGGER.exception('Failed to deliver request')
                self.assertNotIn(secret, '\n'.join(recorded.output))
                self.assertIsNone(outcome.error.__context__)

    def test_apply_uses_the_prepared_profile_even_after_another_prepare(self):
        client = DesktopClient('chat')
        client.preset = Mock()
        control = DesktopControl(client)
        first = {'model': 'astra', 'effort': 'high',
                 'ui': {'model': 'Astra', 'effort': 'High', 'level': 3}}
        second = {'model': 'sol', 'effort': 'medium',
                  'ui': {'model': 'Sol', 'effort': 'Medium', 'level': 2}}

        prepared = control.prepare_profile(LegacyProfileCodec.decode(first))
        control.prepare_profile(LegacyProfileCodec.decode(second))
        client.preset.assert_not_called()
        control.apply_profile(prepared)

        self.assertEqual(prepared.profile, ExecutionProfile('astra', 'high'))
        client.preset.assert_called_once_with('restore', first['ui'])

    def test_history_normalizes_mappings_and_tuples_and_keeps_unknown_status(self):
        cases = [
            ([{'id': 'q'}], [{'turn_id': 'turn'}], [{'status': 'inProgress'}]),
            ([('q',)], [('turn',)], [('inProgress',)]),
        ]
        for queue, active, status in cases:
            with self.subTest(queue=queue):
                query = Mock(side_effect=[queue, active, status, []])
                history = DesktopObservations(query)
                self.assertEqual(history.queued('chat'), {'q'})
                self.assertEqual(history.active('chat'), ('turn',))
                observation = history.observe_status('chat', 'turn')
                self.assertEqual(observation.status, 'inProgress')
                self.assertTrue(observation.status_known)
                self.assertFalse(history.observe_status('chat', 'missing').status_known)

    def test_profile_observation_keeps_canonical_ids_and_rejects_a_missing_chat(self):
        for row in (('astra', 'high'), {'model': 'astra', 'reasoning_effort': 'high'}):
            with self.subTest(row=row):
                query = Mock(side_effect=[[row], []])
                observation = DesktopObservations(query)
                self.assertEqual(observation.profile('chat'), ExecutionProfile('astra', 'high'))
                with self.assertRaisesRegex(DesktopError, 'Selected chat not found'):
                    observation.profile('missing')

    def test_history_lookup_preserves_zero_one_and_multiple_exact_matches(self):
        item = json.dumps({'type': 'userMessage', 'content': [{'type': 'text', 'text': 'prompt'}]})
        for use_mappings in (False, True):
            with self.subTest(mappings=use_mappings):
                rows = ([{'turn_id': turn, 'item_json': item} for turn in ('one', 'two')]
                        if use_mappings else [('one', item), ('two', item)])
                checkpoint = [{'ordinal': 4}] if use_mappings else [(4,)]
                query = Mock(side_effect=[checkpoint, [], rows[:1], rows])
                observation = DesktopObservations(query)
                self.assertEqual(observation.history_checkpoint('chat'), 4)
                empty = observation.match_history('chat', 'prompt', 4)
                self.assertIsNone(empty.unique_turn_id)
                self.assertFalse(empty.ambiguous)
                match = observation.match_history('chat', 'prompt', 4)
                self.assertEqual(match.unique_turn_id, 'one')
                multiple = observation.match_history('chat', 'prompt', 4)
                self.assertIsNone(multiple.unique_turn_id)
                self.assertEqual(multiple.turn_ids, {'one', 'two'})
                self.assertTrue(multiple.ambiguous)
                self.assertTrue(all(call.args[-1] == ('chat', 4) for call in query.call_args_list[1:]))
