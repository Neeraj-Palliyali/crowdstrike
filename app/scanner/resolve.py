"""Async A-record resolution with a timeout and permanent/temporary error classification."""

import asyncio
import socket
from collections.abc import Awaitable, Callable
from ipaddress import IPv4Address
from typing import Any

GetAddrInfo = Callable[..., Awaitable[list[tuple[Any, ...]]]]

# getaddrinfo errors that mean "this name will not resolve", so retrying is pointless.
_PERMANENT = {
    getattr(socket, "EAI_NONAME", -2): "NXDOMAIN (name does not exist)",
    getattr(socket, "EAI_NODATA", -5): "no A record (name exists but has no IPv4 address)",
}


class ResolveError(Exception):
    def __init__(self, message: str, *, permanent: bool):
        super().__init__(message)
        self.permanent = permanent


async def resolve_ipv4(
    host: str, timeout: float, getaddrinfo: GetAddrInfo | None = None
) -> list[str]:
    """Return the host's IPv4 addresses, de-duplicated and sorted numerically.

    Uses the system resolver, so short names go through /etc/resolv.conf search domains
    (in k8s: <name>.<namespace>.svc.cluster.local and so on).
    """
    gai = getaddrinfo or asyncio.get_running_loop().getaddrinfo
    try:
        async with asyncio.timeout(timeout):
            infos = await gai(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except TimeoutError:
        raise ResolveError(
            f"{host}: DNS lookup timed out after {timeout}s", permanent=False
        ) from None
    except socket.gaierror as exc:
        if exc.errno in _PERMANENT:
            raise ResolveError(f"{host}: {_PERMANENT[exc.errno]}", permanent=True) from exc
        raise ResolveError(f"{host}: DNS lookup failed ({exc})", permanent=False) from exc
    ips = {IPv4Address(info[4][0]) for info in infos}
    if not ips:
        raise ResolveError(f"{host}: no A record", permanent=True)
    return [str(ip) for ip in sorted(ips)]
