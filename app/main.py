"""FastAPI application: python -m uvicorn app.main:app"""

import logging

from fastapi import FastAPI
from sqlalchemy import text

from app import errors
from app.api import hosts, scans
from app.config import get_settings
from app.db import SessionDep
from app.errors import ProblemError

logging.basicConfig(level=get_settings().log_level, format="%(asctime)s %(levelname)s %(message)s")

app = FastAPI(
    title="Port Scan Service",
    version="0.1.0",
    description="Scan internal hosts for open interesting TCP ports and track changes over "
    "time. Errors are RFC 7807 application/problem+json.",
)
errors.install(app)
app.include_router(scans.router)
app.include_router(hosts.router)


@app.get("/healthz", tags=["health"], summary="Liveness")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz", tags=["health"], summary="Readiness (checks the database)")
def readyz(session: SessionDep) -> dict:
    try:
        session.execute(text("SELECT 1"))
    except Exception as exc:
        raise ProblemError(503, "Not ready", f"database unavailable: {exc}") from exc
    return {"status": "ready"}
