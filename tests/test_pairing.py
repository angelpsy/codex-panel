import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import pairing

class PairingTests(unittest.TestCase):
    def test_one_use_and_persistent_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            code=pairing.issue(directory)
            token=pairing.redeem(directory,code)
            self.assertTrue(token)
            self.assertIsNone(pairing.redeem(directory,code))
            self.assertTrue(pairing.authorized(directory,pairing.COOKIE+'='+token))
            self.assertFalse(pairing.authorized(directory,pairing.COOKIE+'=wrong'))
            self.assertNotIn(token,(directory/'pairing.json').read_text())
    def test_authorizing_a_session_does_not_use_the_write_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            token = pairing.redeem(directory, pairing.issue(directory))
            with patch.object(pairing, 'state_file', side_effect=AssertionError('write transaction')):
                self.assertTrue(pairing.authorized(directory, pairing.COOKIE + '=' + token))

    def test_expiry_and_attempt_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            with patch.object(pairing.time,'time',return_value=100):code=pairing.issue(directory)
            with patch.object(pairing.time,'time',return_value=401):self.assertIsNone(pairing.redeem(directory,code))
            code=pairing.issue(directory)
            for _ in range(10):self.assertIsNone(pairing.redeem(directory,'invalid'))
            self.assertIsNone(pairing.redeem(directory,code))

    def test_endpoint_sets_secure_cookie_and_checks_origin(self):
        import io
        import importlib.util
        from unittest.mock import Mock
        spec=importlib.util.spec_from_file_location('pair_server',Path(__file__).resolve().parents[1]/'src/server.py')
        server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
        with tempfile.TemporaryDirectory() as tmp,patch.object(server,'DATA',Path(tmp)),patch.dict(server.os.environ,{'PANEL_TLS_CERT':'cert'}):
            code=pairing.issue(Path(tmp))
            body=('{"code":"'+code+'"}').encode()
            handler=object.__new__(server.Handler)
            handler.headers={'Content-Length':str(len(body)),'Origin':'https://panel-example.local:8765','Host':'panel-example.local:8765'}
            handler.rfile=io.BytesIO(body);handler.wfile=io.BytesIO()
            handler.send_response=Mock();handler.send_header=Mock();handler.end_headers=Mock();handler.reply=Mock()
            handler.pair()
            handler.send_response.assert_called_once_with(200)
            cookie=[c.args[1] for c in handler.send_header.call_args_list if c.args[0]=='Set-Cookie'][0]
            for flag in ['Secure','HttpOnly','SameSite=Strict','Max-Age=']:self.assertIn(flag,cookie)
            self.assertTrue(pairing.authorized(Path(tmp),cookie.split(';')[0]))
            handler.headers['Origin']='https://other.example'
            handler.pair()
            self.assertEqual(handler.reply.call_args.args[0],403)
