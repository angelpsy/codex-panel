"""HTTP representation of the browser session credential."""
from http.cookies import CookieError, SimpleCookie

from panel.modules.access.application import valid_session

COOKIE = '__Host-panel-session'


def session_token(header):
    try:
        return SimpleCookie(header)[COOKIE].value
    except (KeyError, ValueError, CookieError):
        return None


def session_authorized(access, header):
    token = session_token(header)
    return token is not None and valid_session(access, token)
