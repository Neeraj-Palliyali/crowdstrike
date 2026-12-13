"""Step 1: schema, migrations and ORM round-trips against real Postgres."""

from ipaddress import IPv4Address

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.models import (
    Scan,
    ScanProfile,
    ScanResult,
    ScanStatus,
    ScanTarget,
    TargetKind,
    TargetStatus,
)
from tests.conftest import alembic_config

pytestmark = pytest.mark.integration


def test_migration_downgrade_then_upgrade(pg_url):
    cfg = alembic_config(pg_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


async def test_orm_roundtrip_with_inet_and_arrays(async_session):
    scan = Scan(profile=ScanProfile.quick, ports=[22, 80, 443], target_count=1)
    target = ScanTarget(
        target="db-01",
        target_kind=TargetKind.hostname,
        resolved_ips=["10.0.0.5", "10.0.0.6"],
        skipped_ips=[],
    )
    scan.targets.append(target)
    async_session.add(scan)
    await async_session.flush()
    # Add via the async_session, not target.results: touching an unloaded relationship in async
    # SQLAlchemy raises MissingGreenlet (no implicit lazy IO).
    async_session.add(
        ScanResult(scan_id=scan.id, scan_target_id=target.id, ip="10.0.0.5", open_ports=[22, 80])
    )
    await async_session.commit()

    async_session.expunge_all()
    loaded = (
        await async_session.execute(
            select(Scan)
            .where(Scan.id == scan.id)
            .options(selectinload(Scan.targets).selectinload(ScanTarget.results))
        )
    ).scalar_one()

    assert loaded.status is ScanStatus.queued
    assert loaded.created_at is not None
    t = loaded.targets[0]
    assert t.status is TargetStatus.pending
    assert t.attempts == 0
    # asyncpg decodes INET to ipaddress objects; the API layer must stringify them.
    assert [IPv4Address(str(ip)) for ip in t.resolved_ips] == [
        IPv4Address("10.0.0.5"),
        IPv4Address("10.0.0.6"),
    ]
    assert t.results[0].open_ports == [22, 80]
    assert str(t.results[0].ip) == "10.0.0.5"


async def test_server_defaults_allow_manual_inserts(async_session):
    """Rows inserted outside the ORM (e.g. from DBeaver) get sane defaults."""
    scan_id = (
        await async_session.execute(
            text(
                "INSERT INTO scans (id, profile, ports, target_count) "
                "VALUES (gen_random_uuid(), 'quick', '{22}', 1) RETURNING id"
            )
        )
    ).scalar_one()
    row = (
        await async_session.execute(
            text(
                "INSERT INTO scan_targets (scan_id, target, target_kind) "
                "VALUES (:s, '10.0.0.1', 'ipv4') RETURNING status, attempts"
            ),
            {"s": scan_id},
        )
    ).one()
    assert (row.status, row.attempts) == ("pending", 0)


async def test_check_constraint_rejects_unknown_status(async_session):
    with pytest.raises(IntegrityError):
        await async_session.execute(
            text(
                "INSERT INTO scans (id, status, profile, ports, target_count) "
                "VALUES (gen_random_uuid(), 'bogus', 'quick', '{22}', 1)"
            )
        )


async def test_target_unique_per_scan(async_session):
    scan = Scan(profile=ScanProfile.quick, ports=[22], target_count=2)
    scan.targets += [
        ScanTarget(target="10.0.0.1", target_kind=TargetKind.ipv4),
        ScanTarget(target="10.0.0.1", target_kind=TargetKind.ipv4),
    ]
    async_session.add(scan)
    with pytest.raises(IntegrityError):
        await async_session.commit()
