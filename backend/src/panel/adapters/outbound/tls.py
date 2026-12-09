"""Local mkcert certificates for the user-run HTTPS entry point."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile


def certificate_names():
    names=['localhost','127.0.0.1','::1']
    result=subprocess.run(['/usr/sbin/scutil','--get','LocalHostName'],check=True,capture_output=True,text=True,timeout=5)
    hostname=result.stdout.strip()
    if not hostname:raise RuntimeError('Не удалось определить локальное имя Mac')
    names.insert(0,hostname+'.local')
    result=subprocess.run(['/sbin/ifconfig'],check=True,capture_output=True,text=True,timeout=5)
    for line in result.stdout.splitlines():
        fields=line.split()
        if len(fields)>1 and fields[0]=='inet':
            address=ipaddress.ip_address(fields[1])
            if not (address.is_loopback or address.is_link_local or address.is_unspecified):
                names.append(str(address))
    return list(dict.fromkeys(names))


def context(cert, key):
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert),str(key))
    return ctx


def prepare(root, env):
    mkcert=shutil.which('mkcert')
    if not mkcert and Path('/opt/homebrew/bin/mkcert').is_file():mkcert='/opt/homebrew/bin/mkcert'
    if not mkcert:raise RuntimeError('Для HTTPS установите mkcert; HTTP автоматически не включается')
    ca=Path(subprocess.run([mkcert,'-CAROOT'],check=True,capture_output=True,text=True,timeout=10).stdout.strip())
    if not (ca/'rootCA.pem').is_file() or not (ca/'rootCA-key.pem').is_file():
        raise RuntimeError('CA mkcert не подготовлен. Выполните mkcert -install на Mac')
    names=certificate_names()
    host=env.get('PANEL_HOST','0.0.0.0')
    if host not in ('0.0.0.0','::') and host not in names:names.append(host)
    directory=root/'.local/tls';directory.mkdir(parents=True,exist_ok=True);directory.chmod(0o700)
    cert=directory/'panel.pem';key=directory/'panel-key.pem';manifest=directory/'certificate.json'
    fingerprint=hashlib.sha256((ca/'rootCA.pem').read_bytes()).hexdigest()
    expected={'names':names,'ca':fingerprint}
    valid=False
    try:
        saved=json.loads(manifest.read_text())
        digest=hashlib.sha256(cert.read_bytes()).hexdigest()
        valid=(saved==dict(expected,certificate=digest) and
            subprocess.run(['/usr/bin/openssl','x509','-in',str(cert),'-checkend','2592000','-noout'],capture_output=True,timeout=10).returncode==0)
        if valid:context(cert,key)
    except (OSError,ValueError,ssl.SSLError):valid=False
    if not valid:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            fresh_cert=Path(tmp)/'panel.pem';fresh_key=Path(tmp)/'panel-key.pem'
            subprocess.run([mkcert,'-cert-file',str(fresh_cert),'-key-file',str(fresh_key),*names],check=True,timeout=30)
            context(fresh_cert,fresh_key)
            fresh_key.chmod(0o600)
            fresh_cert.replace(cert);fresh_key.replace(key)
        expected['certificate']=hashlib.sha256(cert.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(expected,indent=2))
    key.chmod(0o600)
    # Public CA only; the signing key never leaves mkcert's CA directory.
    shutil.copyfile(ca/'rootCA.pem',directory/'rootCA.pem')
    env.update(PANEL_TLS_CERT=str(cert),PANEL_TLS_KEY=str(key),PANEL_TLS_NAMES=json.dumps(names))
    print('Сертификат для доверия на телефоне (AirDrop): '+str(directory/'rootCA.pem'),flush=True)
