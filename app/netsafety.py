import ipaddress
import socket
from urllib.parse import urlsplit


class BlockedTargetError(ValueError):
    pass


def _ensure_public(address: str) -> None:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        # ::ffff:127.0.0.1 is really 127.0.0.1
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        raise BlockedTargetError(f"address {ip} is not a public internet address")


def check_target(url: str, *, allow_private: bool = False, require_https: bool = False) -> None:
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
    # a name can have several addresses, all of them must be public
    for info in infos:
        _ensure_public(info[4][0])
