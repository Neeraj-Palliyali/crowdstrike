"""TCP connect scanner.

A port is "open" if a full TCP handshake succeeds within the timeout. Refused (RST),
timed out (filtered) or unreachable all count as not open. No root or NET_RAW needed.
"""

import asyncio
import contextlib


async def check_port(ip: str, port: int, timeout: float) -> bool:
    try:
        async with asyncio.timeout(timeout):
            _, writer = await asyncio.open_connection(ip, port)
    except OSError:  # refused, unreachable, and TimeoutError (an OSError subclass since 3.11)
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


async def scan_host(
    ip: str,
    ports: list[int],
    *,
    timeout: float,
    global_sem: asyncio.Semaphore,
    per_host_limit: int,
) -> list[int]:
    """Scan ``ports`` on one IP; returns the open ports, sorted.

    Two caps: ``per_host_limit`` stops us hammering a single machine, and ``global_sem``
    (shared across every host a worker is scanning) bounds total sockets in flight.
    The per-host slot is taken first so waiting tasks don't hold global slots.
    """
    host_sem = asyncio.Semaphore(per_host_limit)

    async def probe(port: int) -> int | None:
        async with host_sem, global_sem:
            return port if await check_port(ip, port, timeout) else None

    results = await asyncio.gather(*(probe(p) for p in ports))
    return sorted(p for p in results if p is not None)
