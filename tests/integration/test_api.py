"""Step 3: API endpoints (sync, TestClient) against real Postgres.

Scans are completed by writing results directly (the worker arrives in step 4)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.config import Settings, get_settings
from app.db import get_session
from app.main import app
from app.models import Scan, ScanResult, ScanStatus, ScanTarget, TargetStatus

pytestmark = pytest.mark.integration


@pytest.fixture
def client(db_sessionmaker):
    def session_override():
        with db_sessionmaker() as s:
            yield s

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[get_settings] = lambda: Settings(max_targets=5)
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def complete(db_sessionmaker, scan_id, results: dict[str, dict[str, list[int]]], at=None):
    """Simulate a worker: results = {target: {ip: open_ports}}; targets without results fail."""
    at = at or datetime.now(UTC)
    with db_sessionmaker() as s:
        targets = (
            (s.execute(select(ScanTarget).where(ScanTarget.scan_id == scan_id))).scalars().all()
        )
        for t in targets:
            if t.target in results:
                t.status, t.completed_at = TargetStatus.done, at
                t.resolved_ips = list(results[t.target])
                for ip, ports in results[t.target].items():
                    s.add(
                        ScanResult(
                            scan_id=scan_id,
                            scan_target_id=t.id,
                            ip=ip,
                            open_ports=ports,
                            scanned_at=at,
                        )
                    )
            else:
                t.status, t.error = TargetStatus.failed, "NXDOMAIN (name does not exist)"
        s.execute(
            update(Scan)
            .where(Scan.id == scan_id)
            .values(status=ScanStatus.completed, finished_at=at)
        )
        s.commit()


def submit(client, targets, profile="quick") -> str:
    r = client.post("/v1/scans", json={"targets": targets, "profile": profile})
    assert r.status_code == 202, r.text
    return r.json()["id"]


def test_submit_returns_202_location_and_queues_every_target(client):
    r = client.post("/v1/scans", json={"targets": ["10.0.0.5", "DB-01.", "db-01"]})
    assert r.status_code == 202
    body = r.json()
    assert r.headers["location"] == f"/v1/scans/{body['id']}"
    assert body["status"] == "queued"
    assert body["profile"] == "quick" and body["port_count"] == 114
    assert body["target_count"] == 2  # db-01 deduped
    assert body["progress"] == {"pending": 2, "running": 0, "done": 0, "failed": 0}

    detail = (client.get(r.headers["location"])).json()
    assert [(t["target"], t["kind"], t["resolved_ips"]) for t in detail["targets"]] == [
        ("10.0.0.5", "ipv4", ["10.0.0.5"]),
        ("db-01", "hostname", None),
    ]
    assert "ports" not in detail  # derived from the profile, not stored or returned


def test_invalid_targets_report_every_problem_and_queue_nothing(client, session):
    r = client.post("/v1/scans", json={"targets": ["10.0.0.1", "10.0.0.0/24", "::1", "10.0.0.300"]})
    assert r.status_code == 422
    assert r.headers["content-type"] == "application/problem+json"
    p = r.json()
    assert p["title"] == "Invalid targets"
    assert [e["field"] for e in p["errors"]] == ["targets[1]", "targets[2]", "targets[3]"]
    assert "CIDR" in p["errors"][0]["message"]
    assert "IPv6" in p["errors"][1]["message"]
    assert (session.execute(select(Scan))).first() is None


@pytest.mark.parametrize(
    ("body", "status", "fragment"),
    [
        ({"targets": ["8.8.8.8"]}, 403, "outside ALLOWED_CIDRS"),
        ({"targets": [f"10.0.0.{i}" for i in range(6)]}, 422, "6 targets submitted; max is 5"),
        ({"targets": []}, 422, "targets"),
        ({"targets": ["10.0.0.1"], "profile": "full"}, 422, "profile"),
        ({"targets": ["10.0.0.1"], "ports": [22]}, 422, "custom port lists aren't supported"),
    ],
)
def test_submit_errors(client, body, status, fragment):
    r = client.post("/v1/scans", json=body)
    assert r.status_code == status, r.text
    assert r.headers["content-type"] == "application/problem+json"
    assert fragment in r.text


def test_get_unknown_and_malformed_scan_ids(client):
    r = client.get(f"/v1/scans/{uuid.uuid4()}")
    assert r.status_code == 404 and "not found" in r.json()["detail"]
    r = client.get("/v1/scans/not-a-uuid")
    assert r.status_code == 422 and r.json()["errors"][0]["field"] == "path.scan_id"


def test_completed_scan_detail_includes_results_and_warnings(client, db_sessionmaker):
    sid = submit(client, ["10.0.0.5", "db-01", "nope"])
    complete(
        db_sessionmaker, sid, {"10.0.0.5": {"10.0.0.5": [22, 80]}, "db-01": {"10.0.0.6": [443]}}
    )
    with db_sessionmaker() as s:
        s.execute(
            update(ScanTarget).where(ScanTarget.target == "db-01").values(skipped_ips=["8.8.8.8"])
        )
        s.commit()
    d = (client.get(f"/v1/scans/{sid}")).json()
    assert d["status"] == "completed"
    assert d["progress"] == {"pending": 0, "running": 0, "done": 2, "failed": 1}
    by = {t["target"]: t for t in d["targets"]}
    assert by["10.0.0.5"]["results"][0]["open_ports"] == [22, 80]
    assert by["db-01"]["results"][0]["ip"] == "10.0.0.6"
    assert "8.8.8.8" in by["db-01"]["warnings"][0]
    assert by["nope"]["status"] == "failed" and "NXDOMAIN" in by["nope"]["error"]


def test_diff_two_scans(client, db_sessionmaker):
    a = submit(client, ["10.0.0.5", "db-01"])
    b = submit(client, ["10.0.0.5", "db-01"])
    complete(
        db_sessionmaker, a, {"10.0.0.5": {"10.0.0.5": [22, 80, 443]}, "db-01": {"10.0.0.9": [22]}}
    )
    complete(
        db_sessionmaker, b, {"10.0.0.5": {"10.0.0.5": [22, 80, 8080]}, "db-01": {"10.0.0.7": [22]}}
    )
    d = (client.get(f"/v1/scans/{a}/diff/{b}")).json()
    (h,) = d["hosts"]
    assert (h["ip"], h["opened"], h["closed"], h["unchanged"]) == (
        "10.0.0.5",
        [8080],
        [443],
        [22, 80],
    )
    assert d["only_in_from"][0]["ip"] == "10.0.0.9" and d["only_in_to"][0]["ip"] == "10.0.0.7"
    assert d["failed_targets"] == {"from": [], "to": []}
    assert d["port_coverage"]["compared"] == 114

    d = (client.get(f"/v1/scans/{a}/diff/{b}?ip=10.0.0.9")).json()
    assert d["hosts"] == [] and [x["ip"] for x in d["only_in_from"]] == ["10.0.0.9"]


def test_diff_errors(client, db_sessionmaker):
    a = submit(client, ["10.0.0.5"])
    b = submit(client, ["10.0.0.5"])
    complete(db_sessionmaker, a, {"10.0.0.5": {"10.0.0.5": [22]}})
    r = client.get(f"/v1/scans/{a}/diff/{b}")
    assert r.status_code == 409
    assert "'to' scan" in r.json()["detail"] and "0/1 targets done" in r.json()["detail"]
    r = client.get(f"/v1/scans/{a}/diff/{uuid.uuid4()}")
    assert r.status_code == 404
    r = client.get(f"/v1/scans/{a}/diff/{a}?ip=db-01")
    assert r.status_code == 422


def test_host_history_newest_first_with_pagination_and_via_targets(client, db_sessionmaker):
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    ids = []
    for i in range(3):
        sid = submit(client, ["10.0.0.5", "db-01"])
        # Scan i: both targets resolved to 10.0.0.5 (duplicate rows within one scan).
        complete(
            db_sessionmaker,
            sid,
            {"10.0.0.5": {"10.0.0.5": [22]}, "db-01": {"10.0.0.5": [22, 80 + i]}},
            at=t0 + timedelta(hours=i),
        )
        ids.append(sid)

    r = client.get("/v1/hosts/10.0.0.5/scans?limit=1")
    page = r.json()
    assert [s["scan_id"] for s in page["scans"]] == [ids[2]]  # newest first
    first = page["scans"][0]
    assert first["open_ports"] == [22, 82]  # union of both rows of that scan
    assert first["via_targets"] == ["10.0.0.5", "db-01"]
    seen = [first["scan_id"]]
    while page["next_cursor"]:
        page = (client.get(f"/v1/hosts/10.0.0.5/scans?limit=1&before={page['next_cursor']}")).json()
        seen += [s["scan_id"] for s in page["scans"]]
    assert seen == list(reversed(ids))  # every scan exactly once, never split


def test_host_history_errors(client):
    r = client.get("/v1/hosts/db-01/scans")
    assert r.status_code == 422 and "looked up by IPv4" in r.json()["detail"]
    r = client.get("/v1/hosts/10.0.0.5/scans?before=garbage")
    assert r.status_code == 422 and r.json()["title"] == "Invalid cursor"
    r = client.get("/v1/hosts/10.9.9.9/scans")
    assert r.json() == {"ip": "10.9.9.9", "scans": [], "next_cursor": None}


def test_health(client):
    assert (client.get("/healthz")).json() == {"status": "ok"}
    assert (client.get("/readyz")).json() == {"status": "ready"}
