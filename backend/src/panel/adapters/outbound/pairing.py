"""Pairing credentials used by the Access module."""
import hashlib
import secrets


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

class Credentials:
    digest = staticmethod(digest)

    @staticmethod
    def code():
        return str(secrets.randbelow(100000000)).zfill(8)

    @staticmethod
    def token():
        return secrets.token_urlsafe(32)

    @staticmethod
    def matches(expected, code):
        return secrets.compare_digest(expected, digest(code))
