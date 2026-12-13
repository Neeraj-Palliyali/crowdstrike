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

    A fixed pool of ``per_host_limit`` probers pulls ports from one shared iterator, so
    memory stays flat however many ports there are (one task per port meant ~1.4M tasks
    for a batch of large deep scans). The pool size is also the per-host cap, and
    ``global_sem`` (shared across every host a worker scans) bounds total sockets.
    """
    pending = iter(ports)  # shared: asyncio is single-threaded, next() can't race
    found: list[int] = []

    async def prober() -> None:
        for port in pending:
            async with global_sem:
                if await check_port(ip, port, timeout):
                    found.append(port)

    await asyncio.gather(*(prober() for _ in range(min(per_host_limit, len(ports)))))
    return sorted(found)
