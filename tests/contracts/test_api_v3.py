from io import BytesIO
import json
import sqlite3
import subprocess
import unittest
from unittest.mock import Mock, patch

from panel.adapters.inbound.http import ROUTES
from panel.adapters.inbound.session_cookie import COOKIE
from panel.modules.access.application import AccessDenied, Principal
from panel.modules.chats.application import ChatMetadata, ChatView
from panel.modules.execution.domain.cancellation import CancellationOperation, CancellationTarget
from panel.entry.api import Admission, ApiProblem, OpenChat, Reason, SubmitAction
from panel.adapters.outbound.desktop import DesktopError
from fixtures.panel_runtime import SQLitePanelTestCase
from panel.bootstrap.settings import Settings
from panel.adapters.outbound.codex_reader import DataUnavailable


THREAD = '11111111-1111-4111-8111-111111111111'
REQUEST = '22222222-2222-4222-8222-222222222222'
SCHEMA_DOCUMENT = json.loads((Settings.local().root / 'contracts/http/v3.schema.json').read_text())
SCHEMAS = SCHEMA_DOCUMENT['$defs']


try:
    from jsonschema import Draft202012Validator
except ImportError:
    Draft202012Validator = None


def conforms(value, schema):
    if Draft202012Validator is not None:
        return Draft202012Validator(dict(schema, **{'$defs': SCHEMAS})).is_valid(value)
    return fixture_matches(value, schema)


def fixture_matches(value, schema):
    """Check the small set of keywords used by fixtures in offline test runs."""
    if '$ref' in schema:
        return fixture_matches(value, SCHEMAS[schema['$ref'].split('/')[-1]])
    if 'anyOf' in schema:
        return any(fixture_matches(value, option) for option in schema['anyOf'])
    types = {'object': (dict,), 'array': (list,), 'boolean': (bool,), 'string': (str,),
             'integer': (int,), 'number': (int, float), 'null': (type(None),)}
    declared = schema.get('type')
    if isinstance(declared, str):
        declared = [declared]
    if declared and not any(type(value) in types[name] for name in declared):
        return False
    if 'const' in schema and (type(value) is not type(schema['const']) or value != schema['const']):
        return False
    if 'enum' in schema and value not in schema['enum']:
        return False
    if isinstance(value, dict):
        fields = schema.get('properties', {})
        return (set(schema.get('required', ())) <= value.keys()
                and (schema.get('additionalProperties', True) or value.keys() <= fields.keys())
                and all(fixture_matches(value[name], rule) for name, rule in fields.items() if name in value))
    if isinstance(value, list):
        return (schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', len(value))
                and all(fixture_matches(item, schema.get('items', {})) for item in value))
    return True


class ApiV3Tests(SQLitePanelTestCase):
    def setUp(self):
        super().setUp()
        self.runtime = self.app.runtime
        self.app.credentials.value = 'test-local-credential'
        self.bearer = {'Authorization': 'Bearer test-local-credential'}
        tls = patch.dict('os.environ', {'PANEL_TLS_CERT': 'test-cert'})
        tls.start()
        self.addCleanup(tls.stop)

    def call(self, path, *, headers=None, body=None):
        handler = object.__new__(self.app.handler)
        handler.path = path
        handler.headers = {'Host': 'panel-example.local:8765', **(headers or {})}
        handler.reply = Mock()
        if body is None:
            handler.do_GET()
        else:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            handler.headers['Content-Length'] = str(len(raw))
            handler.rfile = BytesIO(raw)
            handler.do_POST()
        handler.reply.assert_called_once()
        return handler.reply.call_args.args

    def test_cookie_reads_prompt_and_writes_only_from_same_origin(self):
        store = self.app.sessions
        cookie = {'Cookie': COOKIE + '=' + store.redeem(store.issue())}
        payload = {'threadId': THREAD, 'deviceId': 'local_operator'}
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.chats, 'get'), patch.object(self.app.commands.chats, 'navigate') as open_chat:
            self.assertEqual(self.call('/api/open', headers=cookie, body=payload),
                             (403, {'error': 'Недопустимый источник запроса'}))
            same_origin = {'Origin': 'https://panel-example.local:8765'}
            self.assertEqual(self.call('/api/open', headers=same_origin, body=payload),
                             (401, {'error': 'Сопрягите браузер с Mac'}))
            open_chat.assert_not_called()
            for headers in ({**cookie, **same_origin},
                            {**self.bearer, 'Origin': 'https://other.invalid'}):
                self.assertEqual(self.call('/api/open', headers=headers, body=payload),
                                 (200, {'ok': True}))
            self.assertEqual(open_chat.call_count, 2)
            open_chat.assert_called_with(THREAD)

        self.seed_request(REQUEST, threadId=THREAD, prompt="Saved prompt")
        self.assertEqual(self.call('/api/request/' + REQUEST, headers=cookie),
                         (200, {'prompt': 'Saved prompt'}))
        self.assertEqual(self.call('/api/request/' + REQUEST, headers={'Cookie': COOKIE + '=wrong'}),
                         (401, {'error': 'Введите одноразовый код с Mac'}))
        with self.database.transaction() as tx:
            tx.save_metadata('pairing', {'invalid': True})
        self.assertEqual(self.call('/api/request/' + REQUEST, headers=cookie),
                         (401, {'error': 'Введите одноразовый код с Mac'}))
        self.assertEqual(self.call('/api/request/' + REQUEST, headers={**cookie, **self.bearer}),
                         (200, {'prompt': 'Saved prompt'}))

    def test_legacy_validation_and_error_mapping(self):
        path = '/api/open'
        body = {'threadId': THREAD}
        with patch.object(self.app.desktop_data, 'check') as check, \
             patch.object(self.app.chats, 'get'), patch.object(self.app.commands.chats, 'navigate') as open_chat:
            for payload, message in ((b'{', 'Некорректный JSON или размер запроса'),
                                     ([], 'Ожидался JSON-объект'),
                                     ({}, 'Некорректное поле threadId')):
                self.assertEqual(self.call(path, headers=self.bearer, body=payload),
                                 (400, {'error': message}))
            check.assert_not_called()
            self.assertEqual(self.call('/api/run', headers=self.bearer, body=body),
                             (400, {'error': 'Некорректное поле requestId'}))
            self.assertEqual(self.call('/api/mode', headers=self.bearer, body=dict(body, mode=[])),
                             (400, {'error': 'Неизвестный режим'}))
            self.assertEqual(self.call('/api/unknown', headers=self.bearer, body=body),
                             (404, {'error': 'Не найдено'}))
            for error, status, message in (
                (BlockingIOError(), 409, 'Desktop занят другой операцией'),
                (DesktopError('Профиль не подтверждён'), 409, 'Профиль не подтверждён'),
                (TimeoutError('Истекло ожидание'), 504, 'Истекло ожидание'),
                (subprocess.CalledProcessError(1, ['example']), 503, 'Не удалось выполнить команду Desktop'),
            ):
                open_chat.side_effect = error
                self.assertEqual(self.call(path, headers=self.bearer, body=body), (status, {'error': message}))
            check.side_effect = DataUnavailable(self.app.settings.codex_home, 'queue_1.sqlite', 'offline')
            self.assertEqual(self.call('/api/run', headers=self.bearer, body=body),
                             (503, {'error': 'Данные Codex временно недоступны: queue_1.sqlite'}))

    def test_application_entrypoint_and_snapshot_metadata_are_transport_independent(self):
        api = self.app.api
        with self.assertRaises(AccessDenied):
            api.request_prompt(None, REQUEST)
        with self.assertRaises(AccessDenied):
            api.execute({'deviceId': 'local_operator'}, OpenChat(THREAD))
        principal = self.app.access.identify('test-local-credential')
        self.assertIs(principal.principal, Principal.LOCAL_OPERATOR)
        command = OpenChat(THREAD)
        with patch.object(self.app.desktop_data, 'check'), patch.object(self.app.chats, 'get'), \
             patch.object(self.app.commands.chats, 'navigate', side_effect=TimeoutError('timeout')), \
             patch.object(self.app.chats, 'recent', return_value=[]), \
             patch.object(self.app.queries, 'readiness',
                          return_value={'ready': True, 'code': 'ready', 'message': 'Ready'}):
            with self.assertRaises(ApiProblem) as failure:
                api.execute(principal, command)
            self.assertIs(failure.exception.reason, Reason.TIMEOUT)
            first, second = api.snapshot(principal), api.snapshot(principal)
            self.assertEqual((first.epoch, first.revision + 1), (second.epoch, second.revision))
            self.assertFalse(hasattr(first, 'apiVersion'))
            self.assertTrue(first.readiness.ready)
            status, wire = self.call('/api/state', headers=self.bearer)
            self.assertEqual(status, 200)
            self.assertTrue({'epoch', 'revision', 'local_revision', 'prompt'}.isdisjoint(wire))
            self.assertEqual(wire['apiVersion'], 3)
            self.assertTrue(conforms(json.loads(json.dumps(wire)), SCHEMAS['Snapshot']))

    def test_local_and_http_share_queue_command_and_http_serializes_result(self):
        from panel.entry.api import RetryPending, QueueRetry

        with patch.object(self.app.desktop_data, 'check'), patch.object(self.app.chats, 'get'), \
             patch.object(self.app.runtime, 'schedule', return_value=False):
            self.assertEqual(self.app.execute_local(RetryPending(THREAD)), QueueRetry(False))
            status, wire = self.call('/api/queue/retry', headers=self.bearer, body={'threadId': THREAD})
        self.assertEqual((status, wire),
                         (200, {'started': False, 'message': 'Нет доступных запросов для отправки'}))

    def test_local_submit_and_http_replay_share_request_identity(self):
        action = 'review-behavior'
        body = {'threadId': THREAD, 'requestId': REQUEST, 'actionId': action}
        chat = ChatView(ChatMetadata(THREAD, 'Chat'))
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.chats, 'get', return_value=chat), \
             patch.object(self.app.runtime, 'schedule', return_value=False) as schedule:
            self.assertEqual(self.app.execute_local(SubmitAction(REQUEST, THREAD, action)),
                             Admission(REQUEST, True))
            self.assertEqual(self.call('/api/run', headers=self.bearer, body=body),
                             (200, {'requestId': REQUEST}))
            self.assertEqual(self.call('/api/run', headers=self.bearer,
                                       body={**body, 'actionId': 'review-quality'})[0], 409)
        schedule.assert_called_once_with(THREAD)
        with self.database.snapshot() as tx:
            self.assertEqual(tx.request_keys(), [REQUEST])
            self.assertEqual(tx.request(REQUEST)['actionId'], action)
            self.assertEqual(tx.diagnostic_summary()['work'], [{'request_id': REQUEST, 'kind': 'advance'}])

    def test_current_settings_admission_is_durable_and_identity_includes_mode(self):
        body = {'threadId': THREAD, 'requestId': REQUEST, 'actionId': 'review-behavior', 'changeModel': False}
        chat = ChatView(ChatMetadata(THREAD, 'Chat'))
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.chats, 'get', return_value=chat), \
             patch.object(self.app.runtime, 'schedule', return_value=False) as schedule:
            self.assertEqual(self.call('/api/run', headers=self.bearer, body=body)[0], 202)
            self.assertEqual(self.call('/api/run', headers=self.bearer, body=body)[0], 200)
            self.assertEqual(self.call('/api/run', headers=self.bearer, body={**body, 'changeModel': True})[0], 409)
            self.assertEqual(self.call('/api/run', headers=self.bearer, body={**body, 'changeModel': 'false'})[0], 400)
        schedule.assert_called_once_with(THREAD)
        with self.database.snapshot() as tx:
            self.assertIs(tx.request(REQUEST)['changeModel'], False)

    @unittest.skipUnless(Draft202012Validator is not None, 'optional jsonschema dependency unavailable')
    def test_published_schema_is_valid_draft_2020_12(self):
        Draft202012Validator.check_schema(SCHEMA_DOCUMENT)

    def test_route_schema_maps_live_requests_and_negative_fixtures(self):
        fixtures = SCHEMA_DOCUMENT['x-routes']
        self.assertEqual({path for path in fixtures if path.startswith('POST ')},
                         {'POST ' + path for path in ROUTES} | {'POST /api/pair'})
        for route in fixtures.values():
            for schema in ([route['request']] if 'request' in route else []) + list(route['responses'].values()):
                self.assertIn(schema, SCHEMAS)
        for body, code in (({'threadId': THREAD, 'mode': []}, 400),
                           ({'threadId': THREAD, 'mode': 'medium'}, 403)):
            route = fixtures['POST /api/mode']
            if code == 400:
                self.assertFalse(conforms(body, SCHEMAS[route['request']]))
            headers = self.bearer if code == 400 else None
            with patch.object(self.app.desktop_data, 'check'):
                status, response = self.call('/api/mode', headers=headers, body=body)
            self.assertEqual(status, code)
            self.assertTrue(conforms(response, SCHEMAS[route['responses'][str(code)]]))

    def test_cancel_v3_serializes_typed_operation_with_legacy_wire_fields(self):
        operation = CancellationOperation(
            operation_id='op', status='working', request_id=REQUEST, thread=THREAD,
            kind='stop', expected=CancellationTarget('running', turn_id='turn'),
            created_at=100, ui_title='Chat', expires_at=118,
        )
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.commands.execution, 'cancel', return_value=operation) as cancel:
            status, wire = self.call('/api/cancel', headers=self.bearer,
                                     body={'threadId': THREAD, 'requestId': REQUEST, 'kind': 'stop'})
        cancel.assert_called_once_with(REQUEST, THREAD, 'stop')
        self.assertEqual(status, 202)
        self.assertEqual(wire, {'requestId': REQUEST, 'operation': {
            'requestId': REQUEST, 'threadId': THREAD, 'operationId': 'op', 'kind': 'stop',
            'status': 'working', 'expected': {'kind': 'running', 'turnId': 'turn'},
            'createdAt': 100, 'uiTitle': 'Chat', 'expiresAt': 118,
        }})
        self.assertTrue(conforms(wire, SCHEMAS['Cancellation']))

    def test_v3_group_outcome_preserves_completed_turn_and_restoration_error(self):
        self.seed_request(REQUEST, threadId=THREAD, chatTitle='Chat', journal={
            'phase': 'completed_group', 'turnStatus': 'completed',
            'restorationError': 'Codex lost focus during preset selection',
        })
        with patch.object(self.app.desktop_data, 'check'), patch.object(self.app.chats, 'recent', return_value=[]):
            status, wire = self.call('/api/state', headers=self.bearer)
        self.assertEqual(status, 200)
        self.assertTrue(conforms(wire['runs'][0], SCHEMAS['Run']))
        self.assertEqual(wire['runs'][0]['turnStatus'], 'completed')
        self.assertEqual(wire['runs'][0]['error'], 'Codex lost focus during preset selection')

    def test_v3_history_omits_old_cli_diagnostics_containing_prompt(self):
        secret = 'SYNTHETIC_PRIVATE_PROMPT'
        for index, old_error in enumerate((f'Queue delivery uncertain: {secret}',
                                          f"Command '['queue', '--message', '{secret}']' timed out")):
            self.seed_request(str(index), threadId=THREAD, status='needs_attention',
                              chatTitle='Chat', error=old_error, journal={
                                  'phase': 'needs_attention', 'error': old_error,
                              })
        with patch.object(self.app.desktop_data, 'check'), patch.object(self.app.chats, 'recent', return_value=[]):
            status, wire = self.call('/api/state', headers=self.bearer)
        self.assertEqual(status, 200)
        self.assertEqual(len(wire['runs']), 2)
        self.assertTrue(all(run['error'] == 'Не удалось подтвердить доставку запроса в Desktop.'
                            for run in wire['runs']))
        self.assertNotIn(secret, json.dumps(wire))
        self.assertTrue(conforms(json.loads(json.dumps(wire)), SCHEMAS['Snapshot']))

    def test_recheck_reads_desktop_and_never_dispatches(self):
        self.seed_request(REQUEST, threadId=THREAD, status='outcome_unknown', chatTitle='Chat', journal={
            'phase': 'outcome_unknown', 'queueId': 'native', 'prompt': 'exact',
            'afterOrdinal': 0, 'threadId': THREAD,
        })
        payload = {'threadId': THREAD, 'requestId': REQUEST}
        route = '/api/request/recheck'
        results = {'queue': False, 'status': None}

        def query(db, sql, args=()):
            if db == 'queue_1.sqlite':
                return [{'id': 'native'}] if results['queue'] else []
            if 'thread_items' in sql:
                return [{'turn_id': 'turn', 'item_json': json.dumps({
                    'type': 'userMessage', 'content': [{'type': 'text', 'text': 'exact'}],
                })}] if results['status'] else []
            return [{'status': results['status']}]

        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.desktop_data, 'query', side_effect=query) as read, \
             patch.object(self.app.runtime.executor, 'start') as execute:
            self.assertEqual(self.call(route, headers=self.bearer,
                                       body=dict(payload, threadId=REQUEST))[0], 404)
            read.assert_not_called()
            self.assertEqual(self.call(route, headers=self.bearer, body=payload),
                             (200, {'outcome': 'unknown'}))
            self.assertEqual(self.request(REQUEST)['status'], 'outcome_unknown')
            run = self.app.queries.runs()[0]
            self.assertEqual((run.status, run.details['phase']), ('needs_attention', 'outcome_unknown'))
            results['queue'] = True
            self.assertEqual(self.call(route, headers=self.bearer, body=payload),
                             (200, {'outcome': 'queued'}))
            self.assertEqual(self.app.queries.runs()[0].status, 'desktop_queued')
            results.update(queue=False, status='completed')
            self.assertEqual(self.call(route, headers=self.bearer, body=payload),
                             (200, {'outcome': 'completed'}))
            self.assertEqual(self.request(REQUEST)['status'], 'completed_group')
            execute.assert_not_called()

    def test_recheck_does_not_infer_removal_from_ambiguous_history(self):
        self.seed_request(REQUEST, threadId=THREAD, status='outcome_unknown', journal={
            'phase': 'outcome_unknown', 'queueId': 'native', 'prompt': 'exact',
            'afterOrdinal': 0, 'threadId': THREAD,
        })
        item = json.dumps({'type': 'userMessage', 'content': [{'type': 'text', 'text': 'exact'}]})
        rows = [{'turn_id': key, 'item_json': item} for key in ('one', 'two')]
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.desktop_data, 'query', side_effect=[[], rows]) as query:
            self.assertEqual(self.call('/api/request/recheck', headers=self.bearer,
                                       body={'threadId': THREAD, 'requestId': REQUEST}),
                             (200, {'outcome': 'unknown'}))
        self.assertEqual(query.call_count, 2)
        self.assertEqual(self.request(REQUEST)['status'], 'outcome_unknown')
        self.assertNotIn('removalCandidate', self.request(REQUEST))

    def test_native_removal_needs_stable_idle_queue_and_caught_up_history(self):
        home = self.app.settings.data / 'codex'
        home.mkdir()
        rollout = home / 'history.jsonl'
        rollout.write_text('indexed history')
        with sqlite3.connect(home / 'state_5.sqlite') as conn:
            conn.execute('CREATE TABLE threads(id, rollout_path)')
            conn.execute('INSERT INTO threads VALUES (?, ?)', (THREAD, str(rollout)))
        with sqlite3.connect(home / 'queue_1.sqlite') as conn:
            conn.execute('CREATE TABLE queued_items(id, thread_id)')
            conn.execute('CREATE TABLE queued_thread_revisions(revision, thread_id)')
            conn.execute('INSERT INTO queued_thread_revisions VALUES (1, ?)', (THREAD,))
        history = home / 'thread_history_1.sqlite'
        with sqlite3.connect(history) as conn:
            conn.executescript("""
                CREATE TABLE thread_history_projection_state(thread_id, next_rollout_byte_offset, next_rollout_ordinal);
                CREATE TABLE thread_items(thread_id, rollout_ordinal, turn_id, item_json);
                CREATE TABLE thread_turns(thread_id, rollout_ordinal, turn_id, status);
                CREATE TABLE thread_realtime_items(thread_id, rollout_ordinal);
            """)
            conn.execute('INSERT INTO thread_history_projection_state VALUES (?, 0, 10)', (THREAD,))
        now = 100
        with self.using_panel(codex_home=home), patch('time.time', side_effect=lambda: now), \
             patch.object(self.app.runtime, 'readiness', return_value=True), \
             patch.object(self.app.runtime.executor, 'start') as execute:
            self.app.credentials.value = 'test-local-credential'
            self.seed_request(REQUEST, threadId=THREAD, status='outcome_unknown', chatTitle='Chat',
                              journal={'phase': 'outcome_unknown', 'queueId': 'removed', 'prompt': 'exact',
                                       'threadId': THREAD, 'afterOrdinal': 1})
            route = '/api/request/recheck'
            payload = {'threadId': THREAD, 'requestId': REQUEST}
            self.assertEqual(self.call(route, headers=self.bearer, body=payload)[1]['outcome'], 'unknown')
            self.assertNotIn('removalCandidate', self.request(REQUEST))
            with sqlite3.connect(history) as conn:
                conn.execute('UPDATE thread_history_projection_state SET next_rollout_byte_offset=?',
                             (rollout.stat().st_size,))
                conn.execute("INSERT INTO thread_turns VALUES (?, 3, 'other', 'inProgress')", (THREAD,))
            now += 10
            self.app.runtime.recovery_tick()
            self.assertNotIn('removalCandidate', self.request(REQUEST))
            with sqlite3.connect(history) as conn:
                conn.execute("UPDATE thread_turns SET status='completed'")
            self.app.runtime.recovery_tick()
            self.assertIn('removalCandidate', self.request(REQUEST))
            self.assertEqual(self.call(route, headers=self.bearer, body=payload)[1]['outcome'], 'unknown')

            now += 5
            with sqlite3.connect(home / 'queue_1.sqlite') as conn:
                conn.execute('UPDATE queued_thread_revisions SET revision=2')
            self.app.runtime.recovery_tick()
            self.assertEqual(self.request(REQUEST)['status'], 'outcome_unknown')
            now += 5
            self.app.runtime.recovery_tick()
            self.assertEqual(self.request(REQUEST)['status'], 'cancelled')
            self.assertEqual(self.call(route, headers=self.bearer, body=payload)[1]['outcome'], 'deleted')
            execute.assert_not_called()

    def test_background_recheck_resolves_late_history_without_dispatch(self):
        self.seed_request(REQUEST, threadId=THREAD, status='outcome_unknown', journal={
            'phase': 'outcome_unknown', 'queueId': 'native', 'prompt': 'exact',
            'afterOrdinal': 0, 'threadId': THREAD,
        })
        match = {'turn_id': 'late-turn', 'item_json': json.dumps({
            'type': 'userMessage', 'content': [{'type': 'text', 'text': 'exact'}],
        })}
        with patch.object(self.app.desktop_data, 'check'), \
             patch.object(self.app.desktop_data, 'query', side_effect=[[], [match], [{'status': 'completed'}]]), \
             patch.object(self.app.runtime, 'readiness', return_value=True), \
             patch.object(self.app.runtime.executor, 'start') as execute:
            self.app.runtime.recovery_tick()
        self.assertEqual(self.request(REQUEST)['status'], 'completed_group')
        execute.assert_not_called()

    def test_v3_published_contract_covers_commands_and_degraded_snapshot(self):
        payload = {'threadId': THREAD}
        commands = {
            '/api/run': ('RunCommand', dict(payload, requestId=REQUEST, actionId='review-quality')),
            '/api/cancel': ('CancelCommand', dict(payload, requestId=REQUEST, kind='stop')),
            '/api/request/recheck': ('RecheckCommand', dict(payload, requestId=REQUEST)),
            '/api/open': ('ThreadCommand', payload),
            '/api/pin': ('SetPinnedCommand', dict(payload, pinned=True)),
            '/api/mode': ('SetModeCommand', dict(payload, mode='medium')),
            **{f'/api/queue/{name}': ('ThreadCommand', payload) for name in ('retry', 'clear', 'unpause')},
        }
        self.assertEqual(ROUTES.keys(), commands.keys())
        for path, (schema, body) in commands.items():
            with self.subTest(path=path):
                self.assertTrue(conforms(body, SCHEMAS[schema]))
        with patch.object(self.app.desktop_data, 'check', side_effect=DataUnavailable(
                self.app.settings.codex_home, 'queue_1.sqlite', 'offline')):
            status, result = self.call('/api/state', headers=self.bearer)
            self.assertEqual(status, 200)
            self.assertFalse(result['dataReady'])
            self.assertTrue(conforms(json.loads(json.dumps(result)), SCHEMAS['Snapshot']))
        status, result = self.call('/api/state')
        self.assertEqual(status, 401)
        self.assertTrue(conforms(result, SCHEMAS['Error']))
