"""Pairing and session policy independent of persistence and HTTP."""
from dataclasses import dataclass, replace
from enum import Enum
from typing import ContextManager, Optional, Protocol


@dataclass(frozen=True)
class PairingInvitation:
    verifier: str
    expires_at: float
    attempts: int = 0


@dataclass(frozen=True)
class DeviceSession:
    verifier: str
    expires_at: float


class PairingTransaction(Protocol):
    def invitation(self) -> Optional[PairingInvitation]: ...
    def put_invitation(self, invitation: PairingInvitation) -> None: ...
    def consume(self, session: DeviceSession, now: float) -> None: ...


class DeviceSessionStore(Protocol):
    def session(self, verifier: str) -> Optional[DeviceSession]: ...
    def pairing_transaction(self) -> ContextManager[PairingTransaction]: ...


class CredentialService(Protocol):
    def code(self) -> str: ...
    def token(self) -> str: ...
    def digest(self, value: str) -> str: ...
    def matches(self, expected: str, code: str) -> bool: ...


__all__ = ['AccessService', 'AccessPolicy', 'AccessDenied', 'AccessReason',
           'CommandContext', 'Principal', 'DeviceSessionStore', 'CredentialService', 'PairingInvitation', 'DeviceSession', 'PairingTransaction',
           'SESSION_SECONDS', 'CODE_SECONDS', 'ATTEMPT_LIMIT', 'valid_session']

SESSION_SECONDS = 90 * 86400
CODE_SECONDS = 300
ATTEMPT_LIMIT = 10


class Principal(Enum):
    LOCAL_OPERATOR = 'local_operator'
    PAIRED_BROWSER = 'paired_browser'


@dataclass(frozen=True)
class CommandContext:
    principal: Principal


class AccessReason(Enum):
    UNTRUSTED_CLIENT = 'untrusted_client'
    AUTHENTICATION_REQUIRED = 'authentication_required'


class AccessDenied(Exception):
    def __init__(self, reason: AccessReason):
        self.reason = reason
        super().__init__(reason.value)


def valid_session(access, token):
    try:
        return access.authorized(token)
    except (KeyError, ValueError):
        return False


class AccessPolicy:
    """Resolve trusted subjects from credentials presented by an input adapter."""

    def __init__(self, verify_local, sessions):
        self.verify_local = verify_local
        self.sessions = sessions

    def identify(self, local_token=None, session_token=None, *, allow_session=True):
        if local_token is not None and self.verify_local(local_token):
            return CommandContext(Principal.LOCAL_OPERATOR)
        if not allow_session:
            raise AccessDenied(AccessReason.UNTRUSTED_CLIENT)
        if session_token is not None and valid_session(self.sessions(), session_token):
            return CommandContext(Principal.PAIRED_BROWSER)
        raise AccessDenied(AccessReason.AUTHENTICATION_REQUIRED)

    def pair(self, code):
        return self.sessions().redeem(code)


class AccessService:
    def __init__(self, store: DeviceSessionStore, credentials: CredentialService, now):
        self.store = store
        self.credentials = credentials
        self.now = now

    def issue(self):
        code = self.credentials.code()
        with self.store.pairing_transaction() as tx:
            tx.put_invitation(PairingInvitation(self.credentials.digest(code), self.now() + CODE_SECONDS))
        return code

    def redeem(self, code):
        token = None
        with self.store.pairing_transaction() as tx:
            entry = tx.invitation()
            if entry and entry.expires_at > self.now() and entry.attempts < ATTEMPT_LIMIT:
                tx.put_invitation(replace(entry, attempts=entry.attempts + 1))
                if self.credentials.matches(entry.verifier, code):
                    token = self.credentials.token()
                    now = self.now()
                    tx.consume(DeviceSession(self.credentials.digest(token), now + SESSION_SECONDS), now)
        return token

    def authorized(self, token):
        session = self.store.session(self.credentials.digest(token))
        return session is not None and session.expires_at > self.now()
