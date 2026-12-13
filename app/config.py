"""Service configuration, read from environment variables (see README for the full list)."""

from functools import cached_property, lru_cache
from ipaddress import IPv4Network
from typing import Annotated

from fastapi import Depends
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

DEFAULT_ALLOWED_CIDRS = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Driver-agnostic: the API uses psycopg (sync), the worker asyncpg (async). Any of
    # postgresql://, postgresql+psycopg:// or postgresql+asyncpg:// is accepted.
    database_url: str = "postgresql://scanner:scanner@localhost:5432/scanner"
    # API connection pool: FastAPI runs sync endpoints in a 40-thread pool.
    api_pool_size: int = 10
    api_max_overflow: int = 20
    log_level: str = "INFO"

    # Input limits
    max_targets: int = 1000
    max_ips_per_hostname: int = 32
    # Comma-separated CIDRs. Operator config: the API itself does not accept CIDR input.
    allowed_cidrs: str = DEFAULT_ALLOWED_CIDRS

    # Scan profiles: how many ports to take from the ranked list (0 = all ~4,259 ranked ports).
    # Infra extras (see app/scanner/ports.py) are always added on top.
    quick_top_n: int = 100
    deep_top_n: int = 0

    # Scanner
    connect_timeout: float = 1.0
    dns_timeout: float = 3.0
    global_concurrency: int = 500
    per_host_concurrency: int = 50

    # Worker / queue
    lease_seconds: int = 60
    heartbeat_seconds: float = 20
    max_attempts: int = 3
    claim_batch: int = 10
    poll_interval: float = 1.0

    @property
    def sync_database_url(self) -> URL:
        return make_url(self.database_url).set(drivername="postgresql+psycopg")

    @property
    def async_database_url(self) -> URL:
        return make_url(self.database_url).set(drivername="postgresql+asyncpg")

    @cached_property
    def allowed_networks(self) -> tuple[IPv4Network, ...]:
        return tuple(IPv4Network(c.strip()) for c in self.allowed_cidrs.split(",") if c.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


SettingsDep = Annotated[Settings, Depends(get_settings)]
