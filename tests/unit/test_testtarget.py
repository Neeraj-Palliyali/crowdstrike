import socket

import pytest
from fastapi.testclient import TestClient

from app.scanner.tcp import check_port
from testtarget.app import create_app
from testtarget.listeners import ListenerManager, PortInUse, PortNotOpen, PortReserved


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    try:
        for s in socks:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


def connects(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


async def test_open_then_close_is_seen_by_the_scanner():
    m = ListenerManager(host="127.0.0.1")
    (port,) = free_ports(1)
    assert await m.open(port) is True
    assert await m.open(port) is False  # idempotent
    assert await check_port("127.0.0.1", port, 1) is True
    await m.close(port)
    assert await check_port("127.0.0.1", port, 1) is False  # refused (RST), not filtered
    assert m.open_ports() == []


async def test_set_replaces_the_whole_set():
    m = ListenerManager(host="127.0.0.1")
    a, b, c = free_ports(3)
    try:
        assert await m.set({a, b}) == sorted([a, b])
        assert await m.set({b, c}) == sorted([b, c])
        assert [await check_port("127.0.0.1", p, 1) for p in (a, b, c)] == [False, True, True]
    finally:
        await m.close_all()


async def test_reserved_in_use_and_not_open_errors():
    (control,) = free_ports(1)
    m = ListenerManager(host="127.0.0.1", reserved={control})
    with pytest.raises(PortReserved):
        await m.open(control)
    with pytest.raises(PortReserved):
        await m.set({control})
    with pytest.raises(PortNotOpen):
        await m.close(1234)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        with pytest.raises(PortInUse):
            await m.open(busy.getsockname()[1])


def test_control_api_end_to_end():
    initial, extra = free_ports(2)
    manager = ListenerManager(host="127.0.0.1", reserved={9000})
    with TestClient(create_app(manager, [initial])) as client:
        assert client.get("/ports").json() == {"open": [initial]}
        assert connects(initial)

        assert client.post(f"/ports/{extra}").json() == {"open": sorted([initial, extra])}
        assert connects(extra)

        assert client.delete(f"/ports/{initial}").json() == {"open": [extra]}
        assert not connects(initial)

        r = client.put("/ports", json={"open": [initial]})
        assert r.json() == {"open": [initial]}
        assert connects(initial) and not connects(extra)

        assert client.delete(f"/ports/{extra}").status_code == 404
        r = client.post("/ports/9000")
        assert r.status_code == 409 and "reserved" in r.json()["detail"]
        assert client.post("/ports/70000").status_code == 422
        assert client.put("/ports", json={"open": [0]}).status_code == 422
    # Shutdown closes every listener.
    assert not connects(initial)
