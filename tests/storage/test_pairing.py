import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'backend/src'))
from panel.bootstrap.local_services import build_access
from panel.adapters.outbound.sqlite_store import SQLiteSessionStore, SQLiteStore
from fixtures.panel_runtime import sqlite_settings


class PairingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = SQLiteStore(Path(directory.name) / 'fixture.sqlite')
        self.database.initialize()
        self.access = build_access(self.database)

    def test_one_use_and_persistent_session(self):
        code = self.access.issue()
        token = self.access.redeem(code)
        self.assertTrue(token)
        self.assertIsNone(self.access.redeem(code))
        self.assertTrue(build_access(self.database).authorized(token))
        self.assertFalse(self.access.authorized('wrong'))
        with self.database.snapshot() as tx:
            self.assertNotIn(token, str(tx.metadata('pairing')))

    def test_authorizing_a_session_does_not_use_the_write_transaction(self):
        token = self.access.redeem(self.access.issue())
        with patch.object(SQLiteSessionStore, 'edit', side_effect=AssertionError('write transaction')):
            self.assertTrue(self.access.authorized(token))

    def test_concurrent_redeem_consumes_invitation_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        code = self.access.issue()
        barrier = Barrier(2)

        def redeem():
            barrier.wait(timeout=3)
            return self.access.redeem(code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(redeem) for _ in range(2)]
            self.assertEqual(sum(bool(result.result(timeout=5)) for result in results), 1)

    def test_expiry_and_attempt_limit(self):
        from panel.modules.access.application import AccessService
        from panel.adapters.outbound.pairing import Credentials

        store = SQLiteSessionStore(self.database)
        code = AccessService(store, Credentials(), lambda: 100).issue()
        self.assertIsNone(AccessService(store, Credentials(), lambda: 401).redeem(code))
        code = self.access.issue()
        for _ in range(10):
            self.assertIsNone(self.access.redeem('invalid'))
        self.assertIsNone(self.access.redeem(code))

    def test_endpoint_sets_secure_cookie_and_checks_origin(self):
        import io
        import os
        from unittest.mock import Mock
        from panel.bootstrap.container import build_application

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'PANEL_TLS_CERT': 'cert'}):
            app = build_application(sqlite_settings(Path(tmp)))
            code=app.sessions.issue()
            body=('{"code":"'+code+'"}').encode()
            handler=object.__new__(app.handler)
            handler.headers={'Content-Length':str(len(body)),'Origin':'https://panel-example.local:8765','Host':'panel-example.local:8765'}
            handler.rfile=io.BytesIO(body);handler.wfile=io.BytesIO()
            handler.send_response=Mock();handler.send_header=Mock();handler.end_headers=Mock();handler.reply=Mock()
            handler.pair()
            handler.send_response.assert_called_once_with(200)
            cookie=[c.args[1] for c in handler.send_header.call_args_list if c.args[0]=='Set-Cookie'][0]
            for flag in ['Secure','HttpOnly','SameSite=Strict','Max-Age=']:self.assertIn(flag,cookie)
            self.assertTrue(app.sessions.authorized(cookie.split(';')[0].split('=', 1)[1]))
            handler.headers['Origin']='https://other.example'
            handler.pair()
            self.assertEqual(handler.reply.call_args.args[0],403)
