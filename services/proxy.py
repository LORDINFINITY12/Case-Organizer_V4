"""Who is asking, when the app is behind a tunnel or proxy on the same machine.

Through one, every visitor would seem to be this machine itself: one stranger
guessing passwords would shut out everyone, and a secure address would look
like a plain one.  A proxy adds the real address at the end of X-Forwarded-For.
That is believed only from this machine, since anyone else could write it.
A proxy on another machine is set with CASEORG_TRUSTED_PROXY (rate_limit.py).
"""

from __future__ import annotations

from ipaddress import ip_address, ip_network

from flask.sessions import SecureCookieSessionInterface

from services.rate_limit import _get_client_ip


def _address(text: str):
    try:
        found = ip_address((text or "").strip())
    except ValueError:
        return None
    return getattr(found, "ipv4_mapped", None) or found


class LocalProxy:
    def __init__(self, app) -> None:
        self.app = app

    def __call__(self, environ, start_response):
        asking = _address(environ.get("REMOTE_ADDR", ""))
        given = environ.get("HTTP_X_FORWARDED_FOR")
        if given and asking and asking.is_loopback:
            real = _address(given.split(",")[-1])
            if real:
                environ["REMOTE_ADDR"] = str(real)
            if environ.get("HTTP_X_FORWARDED_PROTO", "").strip().lower() == "https":
                environ["wsgi.url_scheme"] = "https"
        return self.app(environ, start_response)


class SessionCookies(SecureCookieSessionInterface):
    """The cookie of a secure page is not sent over a plain one."""

    def get_cookie_secure(self, app) -> bool:
        from flask import request

        return super().get_cookie_secure(app) or bool(request and request.is_secure)


def client_ip() -> str:
    """The visitor's address.  One home or phone has a whole /64 of IPv6 ones."""
    found = _address(_get_client_ip())
    if found is None:
        return "unknown"
    return str(ip_network(f"{found}/64", strict=False).network_address) if found.version == 6 and not found.is_loopback else str(found)
