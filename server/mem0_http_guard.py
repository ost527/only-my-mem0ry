"""Host/Origin check for the shared HTTP backend (standard library only).

The backend has no login: it trusts what can connect to 127.0.0.1. A web page can make the
user's browser do that, under its own Origin or, with DNS rebinding, under its own Host.
FastMCP has such a check, but whether it is on by default changes between the 3.4 releases
that requirements.txt accepts, so the server does not rely on it.
"""
import ipaddress
from urllib.parse import urlsplit


def is_loopback(name) -> bool:
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name or "").is_loopback
    except ValueError:
        return False


def _hostname(url: str):
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def refusal(headers) -> str:
    """Why a request to a loopback server must be refused; "" when it is fine. `headers` is
    ASGI's list of (name, value) byte pairs; every copy of a repeated header counts."""
    def values(name):
        return [v.decode("latin-1").strip() for k, v in headers if k.lower() == name]
    hosts = values(b"host")
    if not hosts or not all(is_loopback(_hostname("//" + h)) for h in hosts):
        return "Host is not this machine"
    if not all(is_loopback(_hostname(o)) for o in values(b"origin")):      # "null" included
        return "Origin is not this machine"
    return ""


class LoopbackOnly:
    """ASGI middleware; use it only when the server listens on a loopback address."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        why = refusal(scope.get("headers") or []) if scope["type"] == "http" else ""
        if not why:
            return await self.app(scope, receive, send)
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body", "body": f"Forbidden: {why}\n".encode()})
