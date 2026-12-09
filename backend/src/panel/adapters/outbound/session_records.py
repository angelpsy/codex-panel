"""Typed session operations over the established verifier records."""
from contextlib import contextmanager

from panel.modules.access.application import DeviceSession, PairingInvitation


class SessionRecords:
    def session(self, verifier):
        expiry = self.read()['sessions'].get(verifier)
        return DeviceSession(verifier, expiry) if expiry is not None else None

    @contextmanager
    def pairing_transaction(self):
        with self.edit() as record:
            yield LegacyPairingTransaction(record)


class LegacyPairingTransaction:
    def __init__(self, record):
        self.record = record

    def invitation(self):
        value = self.record.get('code')
        if value:
            return PairingInvitation(value['digest'], value['expires'], value['attempts'])
        return None

    def put_invitation(self, invitation):
        previous = self.record.get('code')
        fields = dict(digest=invitation.verifier, expires=invitation.expires_at, attempts=invitation.attempts)
        self.record['code'] = dict(previous, **fields) if previous and invitation.attempts else fields

    def consume(self, session, now):
        self.record['sessions'] = {key: expires for key, expires in self.record['sessions'].items()
                                   if expires > now}
        self.record['sessions'][session.verifier] = session.expires_at
        del self.record['code']
