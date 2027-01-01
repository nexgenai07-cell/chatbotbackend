# PATH: apps/ai/client_ip.py
"""
The visitor's real IP for a WebSocket.

Behind Nginx / Railway the socket address is the proxy's, so every guest looked like one visitor and shared one rate
limit. X-Forwarded-For is believed only when the direct peer is a private address (a proxy), and only its LAST entry
is used: that is the one our own proxy wrote. Earlier entries can be typed by the visitor.
"""
import ipaddress


def _ip(value):
    try:
        return ipaddress.ip_address((value or "").strip())
    except ValueError:
        return None


def from_scope(scope):
    client = scope.get("client")
    peer = client[0] if client else None
    address = _ip(peer)
    if address is not None and address.is_global:
        return peer
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            last = _ip(value.decode("latin-1").split(",")[-1])
            if last is not None:
                return str(last)
    return peer
