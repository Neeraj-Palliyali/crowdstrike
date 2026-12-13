"""The Postgres work queue: claim, heartbeat, complete, fail, reap.

Every state change on a target is *fenced*: it only applies if this worker still owns the
target (``worker_id = me AND status = 'running'``). A worker that lost its lease (crash, GC
pause, partition) can never overwrite the work of the worker that took over.
"""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, exists, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Scan,
    ScanProfile,
    ScanResult,
    ScanStatus,
    ScanTarget,
    TargetKind,
    TargetStatus,
)


@dataclass(frozen=True)
class Claimed:
    id: int
    scan_id: UUID
    target: str
    kind: TargetKind
    attempts: int
    profile: ScanProfile


def _owned(target_id: int, worker_id: str):
    return and_(
        ScanTarget.id == target_id,
        ScanTarget.worker_id == worker_id,
        ScanTarget.status == TargetStatus.running,
    )


async def claim(
    session: AsyncSession, worker_id: str, batch: int, lease_s: int, max_attempts: int
) -> list[Claimed]:
    """Atomically take up to ``batch`` targets: pending ones, plus running ones whose lease
    expired (their worker died) that still have attempts left. SKIP LOCKED means concurrent
    workers never block on, or double-claim, the same row."""
    lease = timedelta(seconds=lease_s)
    candidates = (
        select(ScanTarget.id)
        .where(
            or_(
                ScanTarget.status == TargetStatus.pending,
                and_(
                    ScanTarget.status == TargetStatus.running,
                    ScanTarget.lease_expires_at < func.now(),
                    ScanTarget.attempts < max_attempts,
                ),
            )
        )
        .order_by(ScanTarget.id)
        .limit(batch)
        .with_for_update(skip_locked=True)
    )
    rows = (
        await session.execute(
            update(ScanTarget)
            .where(ScanTarget.id.in_(candidates.scalar_subquery()))
            .values(
                status=TargetStatus.running,
                attempts=ScanTarget.attempts + 1,
                worker_id=worker_id,
                lease_expires_at=func.now() + lease,
            )
            .returning(
                ScanTarget.id,
                ScanTarget.scan_id,
                ScanTarget.target,
                ScanTarget.target_kind,
                ScanTarget.attempts,
            )
        )
    ).all()
    if not rows:
        await session.commit()
        return []
    scan_ids = {r.scan_id for r in rows}
    await session.execute(
        update(Scan)
        .where(Scan.id.in_(scan_ids), Scan.status == ScanStatus.queued)
        .values(status=ScanStatus.running, started_at=func.now())
    )
    profiles = dict(
        (await session.execute(select(Scan.id, Scan.profile).where(Scan.id.in_(scan_ids)))).all()
    )
    await session.commit()
    return [
        Claimed(r.id, r.scan_id, r.target, r.target_kind, r.attempts, profiles[r.scan_id])
        for r in sorted(rows, key=lambda r: r.id)
    ]


async def heartbeat(session: AsyncSession, target_id: int, worker_id: str, lease_s: int) -> bool:
    """Extend our lease. False means another worker owns the target now: stop working on it."""
    res = await session.execute(
        update(ScanTarget)
        .where(_owned(target_id, worker_id))
        .values(lease_expires_at=func.now() + timedelta(seconds=lease_s))
    )
    await session.commit()
    return res.rowcount == 1


async def close_scan_if_done(session: AsyncSession, scan_id: UUID) -> bool:
    """Mark the scan completed if no target is pending or running. Call inside the transaction
    that finished a target.

    The scan row is locked first, in its own statement. Under READ COMMITTED each statement
    takes a fresh snapshot, so whoever gets the lock second sees the other's committed target
    and closes the scan. A single UPDATE ... WHERE NOT EXISTS is not enough: two workers
    finishing the last two targets at once would each see the other's as still running, and
    the scan would never complete.
    """
    # FOR NO KEY UPDATE, not FOR UPDATE: inserting scan_results takes a FOR KEY SHARE lock on
    # the parent scans row (FK check). FOR UPDATE conflicts with that, so two workers finishing
    # targets of the same scan deadlocked (caught by test_worker_scans_every_kind_of_target).
    # NO KEY UPDATE doesn't conflict with KEY SHARE but still serializes these checks.
    await session.execute(
        select(Scan.id)
        .where(Scan.id == scan_id)
        .with_for_update(key_share=True)  # = FOR NO KEY UPDATE
    )
    still_open = exists().where(
        ScanTarget.scan_id == scan_id,
        ScanTarget.status.in_([TargetStatus.pending, TargetStatus.running]),
    )
    res = await session.execute(
        update(Scan)
        .where(Scan.id == scan_id, Scan.status != ScanStatus.completed, ~still_open)
        .values(status=ScanStatus.completed, finished_at=func.now())
    )
    return res.rowcount == 1


async def complete(
    session: AsyncSession,
    t: Claimed,
    worker_id: str,
    *,
    resolved_ips: list[str],
    skipped_ips: list[str],
    open_ports: dict[str, list[int]],
) -> bool:
    """Record results (one row per scanned IP) and mark the target done, in one transaction.
    Returns False, writing nothing, if we no longer own the target."""
    res = await session.execute(
        update(ScanTarget)
        .where(_owned(t.id, worker_id))
        .values(
            status=TargetStatus.done,
            completed_at=func.now(),
            resolved_ips=resolved_ips,
            skipped_ips=skipped_ips,
            error=None,
            lease_expires_at=None,
        )
    )
    if res.rowcount != 1:
        await session.rollback()
        return False
    if open_ports:
        await session.execute(
            insert(ScanResult),
            [
                {"scan_id": t.scan_id, "scan_target_id": t.id, "ip": ip, "open_ports": ports}
                for ip, ports in sorted(open_ports.items())
            ],
        )
    await close_scan_if_done(session, t.scan_id)
    await session.commit()
    return True


async def fail(
    session: AsyncSession,
    t: Claimed,
    worker_id: str,
    error: str,
    *,
    retry: bool,
    max_attempts: int,
    resolved_ips: list[str] | None = None,
) -> str | None:
    """Record a failure. Retryable failures with attempts left go back to ``pending``;
    otherwise the target is ``failed`` for good. Returns the new status, or None if we no
    longer own the target."""
    final = not retry or t.attempts >= max_attempts
    values = {"error": error, "lease_expires_at": None, "resolved_ips": resolved_ips}
    if final:
        values |= {"status": TargetStatus.failed, "completed_at": func.now()}
    else:
        values |= {"status": TargetStatus.pending, "worker_id": None}
    res = await session.execute(update(ScanTarget).where(_owned(t.id, worker_id)).values(**values))
    if res.rowcount != 1:
        await session.rollback()
        return None
    if final:
        await close_scan_if_done(session, t.scan_id)
    await session.commit()
    return values["status"].value


async def reap(session: AsyncSession, max_attempts: int) -> int:
    """Fail targets whose worker died on their last attempt, and close their scans. Without
    this they would stay ``running`` forever (claim skips them), and so would their scan."""
    rows = (
        await session.execute(
            update(ScanTarget)
            .where(
                ScanTarget.status == TargetStatus.running,
                ScanTarget.lease_expires_at < func.now(),
                ScanTarget.attempts >= max_attempts,
            )
            .values(
                status=TargetStatus.failed,
                completed_at=func.now(),
                lease_expires_at=None,
                error=f"worker lost during the scan {max_attempts} times; giving up",
            )
            .returning(ScanTarget.scan_id)
        )
    ).all()
    for scan_id in sorted({r.scan_id for r in rows}):
        await close_scan_if_done(session, scan_id)
    await session.commit()
    return len(rows)
