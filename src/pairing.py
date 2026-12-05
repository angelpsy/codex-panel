"""One-use pairing codes and persistent browser sessions, serialized across processes."""
import fcntl
import hashlib
import json
import os
import secrets
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie, CookieError

SESSION_SECONDS = 90 * 86400
COOKIE = '__Host-panel-session'

def read_state(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {'sessions': {}}


@contextmanager
def state_file(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory/'pairing.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory/'pairing.json'
        state = read_state(path)
        yield state
        temporary = path.with_suffix('.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as output:
            json.dump(state, output)
        temporary.replace(path)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def issue(directory):
    code = str(secrets.randbelow(100000000)).zfill(8)
    with state_file(directory) as state:
        state['code'] = {'digest': digest(code), 'expires': time.time()+300, 'attempts': 0}
    return code

def redeem(directory, code):
    token = None
    with state_file(directory) as state:
        entry = state.get('code')
        if entry and entry['expires'] > time.time() and entry['attempts'] < 10:
            entry['attempts'] += 1
            if secrets.compare_digest(entry['digest'], digest(code)):
                token = secrets.token_urlsafe(32)
                now = time.time()
                state['sessions'] = {key: expiry for key, expiry in state['sessions'].items() if expiry > now}
                state['sessions'][digest(token)] = now + SESSION_SECONDS
                del state['code']
    return token

def authorized(directory, header):
    try:
        cookies = SimpleCookie(header)
        token = cookies[COOKIE].value
        # Updates replace the entire file atomically, so readers need no lock.
        state = read_state(directory / 'pairing.json')
        return state['sessions'].get(digest(token), 0) > time.time()
    except (KeyError, ValueError, CookieError):
        return False

if __name__ == '__main__':
    from pathlib import Path
    directory = Path(__file__).resolve().parents[1]/'.local/panel'
    print('Код сопряжения: '+issue(directory))
    print('Введите его на странице панели. Срок действия — 5 минут, до 10 попыток.')
