"""Step 4: queue semantics and the worker, against real Postgres (async, asyncpg)."""

import asyncio
import socket
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from app.api import scans as scans_api
from app.config import Settings, get_settings
from app.db import get_session
from app.main import app
from app.models import (
    Scan,
    ScanProfile,
    ScanResult,
    ScanStatus,
    ScanTarget,
    TargetKind,
    TargetStatus,
)
from app.worker import queue
from app.worker.runner import Worker
from testtarget.listeners import ListenerManager

pytestmark = pytest.mark.integration

LEASE, MAX = 60, 3


async def make_scan(sm, targets) -> uuid.UUID:
    async with sm() as s:
        scan = Scan(
            profile=ScanProfile.quick,
            target_count=len(targets),
            targets=[
                ScanTarget(
                    target=t,
                    target_kind=TargetKind.ipv4 if t[0].isdigit() else TargetKind.hostname,
                )
                for t in targets
            ],
        )
        s.add(scan)
        await s.commit()
        return scan.id


async def claim(sm, worker, n=10):
    async with sm() as s:
        return await queue.claim(s, worker, n, LEASE, MAX)


async def expire_leases(sm):
    async with sm() as s:
        await s.execute(
            update(ScanTarget).values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
        await s.commit()


async def target_rows(sm):
    async with sm() as s:
        return (await s.execute(select(ScanTarget).order_by(ScanTarget.id))).scalars().all()


async def scan_status(sm, scan_id) -> ScanStatus:
    async with sm() as s:
        return (await s.execute(select(Scan.status).where(Scan.id == scan_id))).scalar_one()


# ---- queue semantics ---------------------------------------------------------------------


async def test_concurrent_claims_never_hand_out_a_target_twice(async_db_sessionmaker):
    sm = async_db_sessionmaker
    for i in range(3):
        await make_scan(sm, [f"10.{i}.0.{n}" for n in range(1, 21)])
    batches = await asyncio.gather(*(claim(sm, f"w{i}", 15) for i in range(6)))
    ids = [t.id for b in batches for t in b]
    assert len(ids) == len(set(ids)), "a target was claimed twice"
    leftover = await claim(sm, "late", 100)
    assert len(set(ids) | {t.id for t in leftover}) == 60


async def test_claim_marks_scan_running_and_returns_its_ports(async_db_sessionmaker):
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["10.0.0.1"])
    (t,) = await claim(sm, "w1")
    assert (t.target, t.attempts, t.profile) == ("10.0.0.1", 1, ScanProfile.quick)
    assert await scan_status(sm, sid) is ScanStatus.running
    assert await claim(sm, "w2") == []  # lease is live: nobody else gets it


async def test_expired_lease_is_reclaimed_and_counts_an_attempt(async_db_sessionmaker):
    sm = async_db_sessionmaker
    await make_scan(sm, ["10.0.0.1"])
    await claim(sm, "w1")
    await expire_leases(sm)
    (t,) = await claim(sm, "w2")
    assert t.attempts == 2
    (row,) = await target_rows(sm)
    assert row.worker_id == "w2"


async def test_fenced_complete_discards_a_stale_workers_results(async_db_sessionmaker):
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["10.0.0.1"])
    (t1,) = await claim(sm, "w1")
    await expire_leases(sm)  # w1 "paused"; w2 takes over
    (t2,) = await claim(sm, "w2")
    async with sm() as s:
        assert await queue.complete(
            s, t2, "w2", resolved_ips=["10.0.0.1"], skipped_ips=[], open_ports={"10.0.0.1": [22]}
        )
    async with sm() as s:  # w1 wakes up and tries to write its (stale) result
        assert not await queue.complete(
            s, t1, "w1", resolved_ips=["10.0.0.1"], skipped_ips=[], open_ports={"10.0.0.1": [80]}
        )
    async with sm() as s:
        results = (await s.execute(select(ScanResult.open_ports))).scalars().all()
    assert results == [[22]]
    assert await scan_status(sm, sid) is ScanStatus.completed


async def test_heartbeat_extends_lease_and_detects_takeover(async_db_sessionmaker):
    sm = async_db_sessionmaker
    await make_scan(sm, ["10.0.0.1"])
    (t,) = await claim(sm, "w1")
    async with sm() as s:
        assert await queue.heartbeat(s, t.id, "w1", 600)
    async with sm() as s:
        remaining = (await s.execute(select(ScanTarget.lease_expires_at - func.now()))).scalar_one()
    assert remaining > timedelta(seconds=500)
    await expire_leases(sm)
    await claim(sm, "w2")
    async with sm() as s:
        assert not await queue.heartbeat(s, t.id, "w1", 600)


async def test_retryable_failure_requeues_until_attempts_run_out(async_db_sessionmaker):
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["flaky"])
    for attempt in range(1, MAX + 1):
        (t,) = await claim(sm, "w1")
        assert t.attempts == attempt
        async with sm() as s:
            status = await queue.fail(s, t, "w1", "DNS timed out", retry=True, max_attempts=MAX)
        assert status == ("failed" if attempt == MAX else "pending")
    assert await scan_status(sm, sid) is ScanStatus.completed
    assert await claim(sm, "w1") == []


async def test_reaper_fails_target_out_of_attempts_and_closes_scan(async_db_sessionmaker):
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["10.0.0.1"])
    for _ in range(MAX):  # the worker dies every time
        await claim(sm, "w")
        await expire_leases(sm)
    assert await claim(sm, "w") == []  # out of attempts: not claimable
    async with sm() as s:
        assert await queue.reap(s, MAX) == 1
    (row,) = await target_rows(sm)
    assert row.status is TargetStatus.failed and "3 times" in row.error
    assert await scan_status(sm, sid) is ScanStatus.completed


async def test_last_two_targets_finishing_at_once_still_close_the_scan(async_db_sessionmaker):
    """Deterministic interleaving of the race the plan missed: T1 and T2 each finish one of the
    last two targets. T1 checks while T2's update is uncommitted; T2 must then see T1's commit."""
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["10.0.0.1", "10.0.0.2"])
    a, b = await claim(sm, "w", 2)

    def finish(target_id):
        return update(ScanTarget).where(ScanTarget.id == target_id).values(status=TargetStatus.done)

    async with sm() as t1, sm() as t2:
        await t1.execute(finish(a.id))
        await t2.execute(finish(b.id))  # uncommitted: T1 can't see it
        assert await queue.close_scan_if_done(t1, sid) is False  # T1 sees b still running
        t2_close = asyncio.create_task(queue.close_scan_if_done(t2, sid))
        await asyncio.sleep(0.2)
        assert not t2_close.done(), "T2 should wait for the scan row lock held by T1"
        await t1.commit()
        assert await t2_close is True  # fresh snapshot after the lock: sees a done -> closes
        await t2.commit()
    assert await scan_status(sm, sid) is ScanStatus.completed


# ---- the worker --------------------------------------------------------------------------


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def fake_dns(table: dict[str, list[str] | int]):
    """getaddrinfo stub: name -> list of IPs, or a gaierror errno."""

    async def gai(host, port, **kwargs):
        v = table[host]
        if isinstance(v, int):
            raise socket.gaierror(v, "stub")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in v]

    return gai


def worker_settings(**kw) -> Settings:
    return Settings(**{"poll_interval": 0.05, "connect_timeout": 0.5, **kw})


async def test_worker_scans_every_kind_of_target(async_db_sessionmaker):
    sm = async_db_sessionmaker
    listeners = ListenerManager(host="127.0.0.1")
    # A second loopback address with a *different* open set, so the "mixed" hostname's
    # allowed IP is checked against real ground truth, not just "it was scanned".
    listeners_2 = ListenerManager(host="127.0.0.2")
    p_open, p_also_open, p_closed = free_ports(3)
    await listeners.set({p_open, p_also_open})
    await listeners_2.set({p_also_open})
    try:
        sid = await make_scan(
            sm,
            ["127.0.0.1", "local-name", "nope", "public", "mixed"],
        )
        dns = fake_dns(
            {
                "local-name": ["127.0.0.1"],
                "nope": socket.EAI_NONAME,
                "public": ["93.184.215.14"],
                "mixed": ["127.0.0.2", "8.8.8.8"],
            }
        )
        await Worker(
            worker_settings(),
            sm,
            worker_id="w",
            getaddrinfo=dns,
            ports_for=lambda profile: [p_open, p_also_open, p_closed],
        ).run_until_idle()
    finally:
        await listeners.close_all()
        await listeners_2.close_all()

    assert await scan_status(sm, sid) is ScanStatus.completed
    async with sm() as s:
        rows = {t.target: t for t in (await s.execute(select(ScanTarget))).scalars()}
        results = (await s.execute(select(ScanResult))).scalars().all()
    by_target = {}
    for r in results:
        name = next(t for t in rows.values() if t.id == r.scan_target_id).target
        by_target[(name, str(r.ip))] = r.open_ports
    expected = sorted([p_open, p_also_open])
    assert by_target[("127.0.0.1", "127.0.0.1")] == expected
    assert by_target[("local-name", "127.0.0.1")] == expected
    # Allowed IP scanned with its own ground truth; the public IP skipped, never connected.
    assert by_target[("mixed", "127.0.0.2")] == [p_also_open]
    assert ("mixed", "8.8.8.8") not in by_target
    assert [str(ip) for ip in rows["mixed"].skipped_ips] == ["8.8.8.8"]
    assert rows["nope"].status is TargetStatus.failed and "NXDOMAIN" in rows["nope"].error
    assert rows["nope"].attempts == 1  # permanent: no retry
    assert rows["public"].status is TargetStatus.failed
    assert "outside ALLOWED_CIDRS" in rows["public"].error


async def test_worker_abandons_target_when_its_lease_is_taken(async_db_sessionmaker, monkeypatch):
    sm = async_db_sessionmaker
    await make_scan(sm, ["10.0.0.1"])

    async def slow_scan(*args, **kwargs):
        await asyncio.sleep(5)
        return [22]

    monkeypatch.setattr("app.worker.runner.scan_host", slow_scan)
    w = Worker(worker_settings(heartbeat_seconds=0.05), sm, worker_id="w1")
    (t,) = await w._claim(1)
    task = asyncio.create_task(w.process(t))
    await asyncio.sleep(0.1)
    async with sm() as s:  # another worker takes the target over
        await s.execute(update(ScanTarget).values(worker_id="w2"))
        await s.commit()
    await asyncio.wait_for(task, 2)  # returns promptly instead of scanning for 5s
    async with sm() as s:
        assert (await s.execute(select(ScanResult))).first() is None


async def test_run_loop_and_stop(async_db_sessionmaker):
    sm = async_db_sessionmaker
    sid = await make_scan(sm, ["127.0.0.1"])
    port = free_ports(1)
    w = Worker(worker_settings(), sm, worker_id="w", ports_for=lambda profile: port)
    runner = asyncio.create_task(w.run())
    for _ in range(100):
        if await scan_status(sm, sid) is ScanStatus.completed:
            break
        await asyncio.sleep(0.05)
    w.stop()
    await asyncio.wait_for(runner, 2)
    assert await scan_status(sm, sid) is ScanStatus.completed


# ---- end to end through the API ----------------------------------------------------------


async def test_end_to_end_submit_scan_close_port_rescan_diff(
    async_db_sessionmaker, db_sessionmaker, monkeypatch
):
    listeners = ListenerManager(host="127.0.0.1")
    a, b, c = free_ports(3)
    await listeners.set({a, b})
    monkeypatch.setattr(scans_api, "profile_ports", lambda profile, settings: [a, b, c])

    def session_override():
        with db_sessionmaker() as s:
            yield s

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_settings] = lambda: Settings()
    worker = Worker(
        worker_settings(), async_db_sessionmaker, worker_id="w", ports_for=lambda p: [a, b, c]
    )
    try:
        with TestClient(app) as client:
            first = client.post("/v1/scans", json={"targets": ["127.0.0.1"]}).json()["id"]
            await worker.run_until_idle()
            await listeners.set({b, c})  # ground truth changes: a closes, c opens
            second = client.post("/v1/scans", json={"targets": ["127.0.0.1"]}).json()["id"]
            await worker.run_until_idle()

            d1 = client.get(f"/v1/scans/{first}").json()
            assert d1["status"] == "completed"
            assert d1["targets"][0]["results"][0]["open_ports"] == sorted([a, b])
            diff = client.get(f"/v1/scans/{first}/diff/{second}").json()
            (h,) = diff["hosts"]
            assert (h["opened"], h["closed"], h["unchanged"]) == ([c], [a], [b])
            history = client.get("/v1/hosts/127.0.0.1/scans").json()
            assert [s["scan_id"] for s in history["scans"]] == [second, first]
    finally:
        app.dependency_overrides.clear()
        await listeners.close_all()
