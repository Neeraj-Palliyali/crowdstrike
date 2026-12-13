"""Shared fixtures.

Integration tests run against a real Postgres 16 in a throwaway container (testcontainers),
migrated with Alembic exactly as in production. SKIP LOCKED, INET and array semantics can't be
faithfully faked with SQLite.

- ``session`` / ``db_sessionmaker``: sync (psycopg), as used by the API.
- ``async_session`` / ``async_db_sessionmaker``: async (asyncpg), as used by the worker.
"""

from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker

TRUNCATE = text("TRUNCATE scans, scan_targets, scan_results RESTART IDENTITY CASCADE")


def alembic_config(url: str) -> Config:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    """Start Postgres once per test session and migrate it to head. Yields a postgresql:// URL."""
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:  # pragma: no cover
        pytest.skip("testcontainers not installed")
    try:
        container = PostgresContainer("postgres:16-alpine", driver=None)
        container.start()
    except Exception as exc:  # Docker not available
        pytest.skip(f"Docker/Postgres unavailable: {exc}")
    try:
        url = (
            f"postgresql://{container.username}:{container.password}"
            f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
            f"/{container.dbname}"
        )
        command.upgrade(alembic_config(url), "head")
        yield url
    finally:
        container.stop()


@pytest.fixture(scope="session")
def engine(pg_url: str) -> Iterator[Engine]:
    eng = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    yield eng
    eng.dispose()


@pytest.fixture
def db_sessionmaker(engine: Engine) -> Iterator[sessionmaker[Session]]:
    yield sessionmaker(engine, expire_on_commit=False)
    with engine.begin() as conn:
        conn.execute(TRUNCATE)


@pytest.fixture
def session(db_sessionmaker: sessionmaker[Session]) -> Iterator[Session]:
    with db_sessionmaker() as s:
        yield s


@pytest.fixture(scope="session")
async def async_engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(make_url(pg_url).set(drivername="postgresql+asyncpg"))
    yield eng
    await eng.dispose()


@pytest.fixture
async def async_db_sessionmaker(
    async_engine: AsyncEngine,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    yield async_sessionmaker(async_engine, expire_on_commit=False)
    async with async_engine.begin() as conn:
        await conn.execute(TRUNCATE)


@pytest.fixture
async def async_session(
    async_db_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with async_db_sessionmaker() as s:
        yield s
