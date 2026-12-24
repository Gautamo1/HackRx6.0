"""SSRF protection for user-supplied document URLs.

Pure helpers (no FastAPI/requests imports) so the rules are unit-testable.
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    """User-supplied URL is not a safe public http(s) target."""


def is_global_ip(value: str) -> bool:
    """True only for publicly routable unicast IPs (rejects loopback, RFC1918,
    link-local/cloud-metadata, CGNAT, unspecified, multicast, reserved, and
    IPv4-mapped private IPv6)."""
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


@dataclass(frozen=True)
class ValidatedURL:
    url: str
    hostname: str
    addresses: tuple[str, ...]


def _default_resolver(host: str, port: int):
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def validate_public_url(
    url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    resolver: Callable[[str, int], list] = _default_resolver,
) -> ValidatedURL:
    """Validate that ``url`` is http(s) and resolves only to public IPs.

    Optional ``allowed_hosts`` restricts hostnames (exact or subdomain).
    Raises ``UnsafeURLError`` with a user-safe message.
    """
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("URL is required")

    raw = url.strip()
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise UnsafeURLError("URL contains control characters")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise UnsafeURLError("Only http:// and https:// URLs are supported")

    if parts.username is not None or parts.password is not None:
        raise UnsafeURLError("URLs containing credentials are not allowed")

    hostname = (parts.hostname or "").rstrip(".").lower()
    if not hostname:
        raise UnsafeURLError("URL must include a hostname")

    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise UnsafeURLError("URL has an invalid port") from exc
    if not (1 <= port <= 65535):
        raise UnsafeURLError("URL has an invalid port")

    if allowed_hosts is not None:
        allowed = [h.strip().lower().rstrip(".") for h in allowed_hosts if h and h.strip()]
        if allowed and not any(hostname == a or hostname.endswith("." + a) for a in allowed):
            raise UnsafeURLError("Host is not in ALLOWED_DOWNLOAD_HOSTS")

    try:
        infos = resolver(hostname, port)
    except OSError as exc:
        raise UnsafeURLError("Could not resolve hostname") from exc

    addresses: list[str] = []
    for info in infos or []:
        try:
            addr = info[4][0]
        except (IndexError, TypeError):
            continue
        if addr not in addresses:
            addresses.append(addr)

    if not addresses:
        raise UnsafeURLError("Hostname did not resolve to any address")
    for addr in addresses:
        if not is_global_ip(addr):
            raise UnsafeURLError("URL resolves to a non-public address")

    return ValidatedURL(url=raw, hostname=hostname, addresses=tuple(addresses))


def parse_allowed_hosts(value: str | None) -> list[str] | None:
    if not value:
        return None
    hosts = [h.strip().lower() for h in value.split(",") if h.strip()]
    return hosts or None
