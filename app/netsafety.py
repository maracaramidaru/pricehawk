"""
Outgoing-request safety (SSRF protection).

SSRF = Server-Side Request Forgery: the attacker cannot reach an internal address (localhost, the cloud metadata
service at 169.254.169.254, a private network), but they can ask OUR server to call it for them, by registering it
as a webhook URL. The defence: before every outgoing call, resolve the host name and refuse anything that is not
a public internet address.
"""
import ipaddress
import socket
from urllib.parse import urlsplit


class BlockedTargetError(ValueError):
    """The URL points somewhere our server must not call."""


def _ensure_public(address: str) -> None:
    ip = ipaddress.ip_address(address.split("%", 1)[0])             # drop an IPv6 scope id such as fe80::1%eth0
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped                                         # ::ffff:127.0.0.1 is really 127.0.0.1
    # is_global is False for private, loopback, link-local (169.254.x.x), reserved, "this network" and the
    # carrier-grade NAT range 100.64.0.0/10. Multicast is refused explicitly.
    if not ip.is_global or ip.is_multicast:
        raise BlockedTargetError(f"address {ip} is not a public internet address")


def check_target(url: str, *, allow_private: bool = False, require_https: bool = False) -> None:
    """Raise BlockedTargetError unless `url` is safe to call. Resolves DNS, so call it from a thread in async code."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedTargetError("only http and https URLs are allowed")
    if require_https and parts.scheme != "https":
        raise BlockedTargetError("https is required")
    if not parts.hostname:
        raise BlockedTargetError("the URL has no host")
    if parts.username is not None or parts.password is not None:
        raise BlockedTargetError("credentials inside the URL are not allowed")
    if allow_private:
        return
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, ValueError) as exc:
        raise BlockedTargetError(f"the host cannot be resolved ({type(exc).__name__})") from exc
    if not infos:
        raise BlockedTargetError("the host cannot be resolved")
    for info in infos:                                              # a name can have several addresses: ALL must be public
        _ensure_public(info[4][0])
