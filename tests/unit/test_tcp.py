import asyncio
import socket
import time

from app.scanner import tcp
from app.scanner.tcp import check_port, scan_host


async def _handler(reader, writer):
    writer.close()


async def _listen() -> tuple[asyncio.Server, int]:
    server = await asyncio.start_server(_handler, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _free_port() -> int:
    """A port with nothing listening (bind, read the port, release it)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_open_and_closed_ports():
    server, open_port = await _listen()
    closed_port = _free_port()
    try:
        assert await check_port("127.0.0.1", open_port, 1) is True
        assert await check_port("127.0.0.1", closed_port, 1) is False
    finally:
        server.close()
        await server.wait_closed()


async def test_port_closed_between_two_scans_is_detected():
    server, port = await _listen()
    sem = asyncio.Semaphore(100)
    assert await scan_host("127.0.0.1", [port], timeout=1, global_sem=sem, per_host_limit=10) == [
        port
    ]
    server.close()
    await server.wait_closed()
    assert await scan_host("127.0.0.1", [port], timeout=1, global_sem=sem, per_host_limit=10) == []


async def test_scan_host_returns_sorted_open_ports_only():
    servers = [await _listen() for _ in range(3)]
    open_ports = [p for _, p in servers]
    closed = [_free_port() for _ in range(5)]
    try:
        found = await scan_host(
            "127.0.0.1",
            closed + open_ports,
            timeout=1,
            global_sem=asyncio.Semaphore(100),
            per_host_limit=4,
        )
        assert found == sorted(open_ports)
    finally:
        for s, _ in servers:
            s.close()
            await s.wait_closed()


async def test_unresponsive_host_times_out_as_not_open():
    # TEST-NET-1 (RFC 5737) is never routed: either times out or fails fast, never open.
    start = time.monotonic()
    assert await check_port("192.0.2.1", 80, 0.3) is False
    assert time.monotonic() - start < 1.0


async def test_global_and_per_host_caps_are_respected(monkeypatch):
    """Scan two hosts at once with a fake probe that records how many probes overlap."""
    in_flight: dict[str, int] = {"total": 0, "a": 0, "b": 0}
    peak = dict.fromkeys(in_flight, 0)

    async def fake_check(ip, port, timeout):
        for k in ("total", ip):
            in_flight[k] += 1
            peak[k] = max(peak[k], in_flight[k])
        await asyncio.sleep(0.01)
        for k in ("total", ip):
            in_flight[k] -= 1
        return port % 2 == 0

    monkeypatch.setattr(tcp, "check_port", fake_check)
    global_sem = asyncio.Semaphore(5)
    a, b = await asyncio.gather(
        scan_host("a", list(range(40)), timeout=1, global_sem=global_sem, per_host_limit=3),
        scan_host("b", list(range(40)), timeout=1, global_sem=global_sem, per_host_limit=3),
    )
    assert a == b == list(range(0, 40, 2))
    assert peak["a"] == 3 and peak["b"] == 3  # per-host cap reached, never exceeded
    assert peak["total"] == 5  # global cap reached, never exceeded


async def test_task_count_stays_flat_for_large_port_lists(monkeypatch):
    """One task per port would create 4,266 tasks for a deep scan; the pool keeps it at 50."""
    peak_tasks = 0

    async def fake_check(ip, port, timeout):
        nonlocal peak_tasks
        peak_tasks = max(peak_tasks, len(asyncio.all_tasks()))
        await asyncio.sleep(0)
        return port == 4242

    monkeypatch.setattr(tcp, "check_port", fake_check)
    found = await scan_host(
        "h", list(range(1, 4267)), timeout=1, global_sem=asyncio.Semaphore(500), per_host_limit=50
    )
    assert found == [4242]
    assert peak_tasks <= 50 + 1  # 50 probers + the test's own task


async def test_empty_port_list():
    assert (
        await scan_host("h", [], timeout=1, global_sem=asyncio.Semaphore(1), per_host_limit=5) == []
    )
