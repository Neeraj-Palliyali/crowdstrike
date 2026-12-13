"""Worker loop: reap, claim, then for each target resolve -> scan every allowed IP -> complete,
with a heartbeat keeping the lease alive while it runs."""

import asyncio
import contextlib
import logging
import os
import random
import socket
import uuid
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import ScanProfile, TargetKind
from app.scanner.ports import profile_ports
from app.scanner.resolve import GetAddrInfo, ResolveError, resolve_ipv4
from app.scanner.tcp import scan_host
from app.services.targets import NoAllowedIPs, TooManyIPs, plan_scan_ips
from app.worker import queue
from app.worker.queue import Claimed

log = logging.getLogger("worker")


class Worker:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        worker_id: str | None = None,
        getaddrinfo: GetAddrInfo | None = None,
        ports_for: Callable[[ScanProfile], list[int]] | None = None,
    ):
        self.s = settings
        self.sessions = sessionmaker
        self.id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.getaddrinfo = getaddrinfo
        # Port list comes from the scan's profile; injectable so tests can use ephemeral ports.
        self.ports_for = ports_for or (lambda profile: profile_ports(profile, settings))
        self.global_sem = asyncio.Semaphore(settings.global_concurrency)
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    # ---- main loop -------------------------------------------------------------------------

    async def run(self) -> None:
        """Keep up to ``claim_batch`` targets in flight; top up as they finish."""
        log.info("worker %s started", self.id)
        tasks: set[asyncio.Task] = set()
        backoff = self.s.poll_interval
        while not self._stop.is_set():
            try:
                async with self.sessions() as session:
                    if reaped := await queue.reap(session, self.s.max_attempts):
                        log.warning("reaped %d target(s) that ran out of attempts", reaped)
                free = self.s.claim_batch - len(tasks)
                claimed = await self._claim(free) if free > 0 else []
                backoff = self.s.poll_interval
            except Exception:  # DB down etc.: don't crash-loop, back off and retry
                log.exception("queue unavailable; retrying in %.1fs", backoff)
                await self._sleep(backoff)
                backoff = min(backoff * 2, 30)
                continue
            for t in claimed:
                tasks.add(asyncio.create_task(self.process(t)))
            if tasks:
                _, tasks = await asyncio.wait(
                    tasks, timeout=self.s.poll_interval, return_when=asyncio.FIRST_COMPLETED
                )
                tasks = set(tasks)
            else:
                await self._sleep(self.s.poll_interval * random.uniform(0.5, 1.5))
        # Shutdown: no hand-back (cut). In-flight targets are abandoned; their leases expire
        # and another worker reclaims them.
        for t in tasks:
            t.cancel()
        log.info(
            "worker %s stopped (%d in-flight target(s) left to lease expiry)", self.id, len(tasks)
        )

    async def run_until_idle(self) -> None:
        """Test/ops helper: process batches until nothing is claimable."""
        while claimed := await self._claim(self.s.claim_batch):
            await asyncio.gather(*(self.process(t) for t in claimed))

    async def _claim(self, n: int) -> list[Claimed]:
        async with self.sessions() as session:
            return await queue.claim(session, self.id, n, self.s.lease_seconds, self.s.max_attempts)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), seconds)

    # ---- one target --------------------------------------------------------------------------

    async def process(self, t: Claimed) -> None:
        lease_lost = asyncio.Event()
        work = asyncio.create_task(self._scan_target(t))
        hb = asyncio.create_task(self._heartbeat(t, work, lease_lost))
        try:
            await work
        except asyncio.CancelledError:
            work.cancel()  # also when *we* are cancelled (shutdown): never orphan the scan
            if not lease_lost.is_set():
                raise
            log.warning("target %s (%s): lease lost to another worker, abandoned", t.id, t.target)
        finally:
            hb.cancel()

    async def _heartbeat(self, t: Claimed, work: asyncio.Task, lease_lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(self.s.heartbeat_seconds)
            try:
                async with self.sessions() as session:
                    ok = await queue.heartbeat(session, t.id, self.id, self.s.lease_seconds)
            except Exception:
                log.exception("heartbeat failed for target %s; will retry", t.id)
                continue
            if not ok:
                lease_lost.set()
                work.cancel()
                return

    async def _scan_target(self, t: Claimed) -> None:
        resolved: list[str] | None = None
        try:
            if t.kind is TargetKind.ipv4:
                resolved = [t.target]
            else:
                resolved = await resolve_ipv4(t.target, self.s.dns_timeout, self.getaddrinfo)
            to_scan, skipped = plan_scan_ips(
                t.target, resolved, self.s.allowed_networks, self.s.max_ips_per_hostname
            )
        except ResolveError as exc:
            await self._fail(t, str(exc), retry=not exc.permanent)
            return
        except (NoAllowedIPs, TooManyIPs) as exc:
            await self._fail(t, str(exc), retry=False, resolved=resolved)
            return

        ports = self.ports_for(t.profile)
        try:
            results = await asyncio.gather(
                *(
                    scan_host(
                        ip,
                        ports,
                        timeout=self.s.connect_timeout,
                        global_sem=self.global_sem,
                        per_host_limit=self.s.per_host_concurrency,
                    )
                    for ip in to_scan
                )
            )
        except Exception as exc:  # unexpected scanner error: retry on another attempt
            log.exception("target %s (%s): scan error", t.id, t.target)
            await self._fail(t, f"scan error: {exc}", retry=True, resolved=resolved)
            return

        async with self.sessions() as session:
            ok = await queue.complete(
                session,
                t,
                self.id,
                resolved_ips=resolved,
                skipped_ips=skipped,
                open_ports=dict(zip(to_scan, results, strict=True)),
            )
        if ok:
            log.info(
                "target %s (%s) done: %s",
                t.id,
                t.target,
                dict(zip(to_scan, results, strict=True)),
            )
        else:
            log.warning(
                "target %s (%s): lease lost before completing; results discarded", t.id, t.target
            )

    async def _fail(
        self, t: Claimed, error: str, *, retry: bool, resolved: list[str] | None = None
    ) -> None:
        async with self.sessions() as session:
            status = await queue.fail(
                session,
                t,
                self.id,
                error,
                retry=retry,
                max_attempts=self.s.max_attempts,
                resolved_ips=resolved,
            )
        log.warning("target %s (%s): %s -> %s", t.id, t.target, error, status or "lease lost")
