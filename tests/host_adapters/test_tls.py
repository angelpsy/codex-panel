import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'backend/src'))
from panel.adapters.outbound import tls as tls
class CertificateTests(unittest.TestCase):
    def test_names_include_hostname_and_current_lan(self):
        results=[SimpleNamespace(stdout='panel-example\n'),SimpleNamespace(stdout='inet 127.0.0.1\ninet 192.168.1.4\ninet 169.254.1.2\n')]
        with patch.object(tls.subprocess,'run',side_effect=results):
            self.assertEqual(tls.certificate_names(),['panel-example.local','localhost','127.0.0.1','::1','192.168.1.4'])

    def exercise(self,changed=False,expired=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); ca=root/'ca';ca.mkdir()
            (ca/'rootCA.pem').write_text('public ca');(ca/'rootCA-key.pem').write_text('private ca')
            directory=root/'.local/tls';directory.mkdir(parents=True)
            (directory/'panel.pem').write_text('certificate');(directory/'panel-key.pem').write_text('key')
            manifest={'names':['old.local'] if changed else ['panel-example.local'],'ca':hashlib.sha256(b'public ca').hexdigest(),'certificate':hashlib.sha256(b'certificate').hexdigest()}
            (directory/'certificate.json').write_text(json.dumps(manifest))
            generated=[]
            def run(args,**kwargs):
                if '-CAROOT' in args:return SimpleNamespace(stdout=str(ca))
                if '-checkend' in args:return SimpleNamespace(returncode=int(expired))
                generated.append(args)
                Path(args[args.index('-cert-file')+1]).write_text('new cert')
                Path(args[args.index('-key-file')+1]).write_text('new key')
                return SimpleNamespace(returncode=0)
            env={}
            with patch.object(tls.shutil,'which',return_value='mkcert'),patch.object(tls,'certificate_names',return_value=['panel-example.local']),patch.object(tls,'context'),patch.object(tls.subprocess,'run',side_effect=run):
                tls.prepare(root,env)
            self.assertEqual(len(generated),int(changed or expired))
            self.assertEqual((directory/'rootCA.pem').read_text(),'public ca')
            self.assertFalse((directory/'rootCA-key.pem').exists())
            self.assertEqual((directory/'panel-key.pem').stat().st_mode & 0o777,0o600)
            self.assertEqual(json.loads(env['PANEL_TLS_NAMES']),['panel-example.local'])
    def test_reuses_valid_certificate(self):self.exercise()
    def test_reissues_after_address_change(self):self.exercise(changed=True)
    def test_reissues_before_expiry(self):self.exercise(expired=True)
