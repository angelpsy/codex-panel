"""Addresses shown by the local panel launcher."""
import ipaddress
import json
import subprocess

def startup_links(host, port, token, env):
    if env.get('PANEL_TLS_CERT'):
        names=json.loads(env['PANEL_TLS_NAMES'])
        addresses=names if host in ('0.0.0.0','::') else [host]
        return [('На этом Mac' if name in ('localhost','127.0.0.1','::1') else 'В сети',
                 'https://'+('['+name+']' if ':' in name else name)+':'+str(port)+'/')
                for name in addresses]

    if host != '0.0.0.0':
        return [("Codex Panel", f'http://{host}:{port}/#'+token)]
    links=[("На этом Mac", f'http://127.0.0.1:{port}/#'+token)]
    try:
        output=subprocess.run(['/sbin/ifconfig'],check=True,capture_output=True,text=True,timeout=5).stdout
        interface=''
        seen=set()
        for line in output.splitlines():
            if line and not line[0].isspace():
                interface=line.split(':',1)[0]
            fields=line.split()
            if len(fields)>1 and fields[0]=='inet':
                address=ipaddress.IPv4Address(fields[1])
                if not (address.is_loopback or address.is_link_local or address.is_unspecified) and address not in seen:
                    seen.add(address)
                    links.append((f'В сети ({interface})',f'http://{address}:{port}/#'+token))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return links
