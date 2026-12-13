"""Control API for the test target (Swagger UI at /docs)."""

import os
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path
from pydantic import BaseModel, Field

from testtarget.listeners import (
    ListenerError,
    ListenerManager,
    PortInUse,
    PortNotOpen,
    PortReserved,
)

Port = Annotated[int, Field(ge=1, le=65535)]
PortParam = Annotated[int, Path(ge=1, le=65535)]


class PortSet(BaseModel):
    open: list[Port]


def _http_error(exc: ListenerError) -> HTTPException:
    if isinstance(exc, PortNotOpen):
        return HTTPException(404, str(exc))
    if isinstance(exc, PortReserved | PortInUse):
        return HTTPException(409, str(exc))
    return HTTPException(500, str(exc))


def create_app(manager: ListenerManager, initial: list[int]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await manager.set(set(initial))
        yield
        await manager.close_all()

    app = FastAPI(
        title="Port scan test target",
        description="Opens and closes real TCP listeners on demand, as ground truth for scans.",
        lifespan=lifespan,
    )

    @app.get("/ports", response_model=PortSet, summary="List open ports")
    async def list_ports() -> PortSet:
        return PortSet(open=manager.open_ports())

    @app.put("/ports", response_model=PortSet, summary="Replace the set of open ports")
    async def set_ports(body: PortSet) -> PortSet:
        try:
            return PortSet(open=await manager.set(set(body.open)))
        except ListenerError as exc:
            raise _http_error(exc) from exc

    @app.post("/ports/{port}", response_model=PortSet, summary="Open one port")
    async def open_port(port: PortParam) -> PortSet:
        try:
            await manager.open(port)
        except ListenerError as exc:
            raise _http_error(exc) from exc
        return PortSet(open=manager.open_ports())

    @app.delete("/ports/{port}", response_model=PortSet, summary="Close one port")
    async def close_port(port: PortParam) -> PortSet:
        try:
            await manager.close(port)
        except ListenerError as exc:
            raise _http_error(exc) from exc
        return PortSet(open=manager.open_ports())

    return app


def app_from_env() -> FastAPI:
    control_port = int(os.environ.get("CONTROL_PORT", "9000"))
    initial = [int(p) for p in os.environ.get("OPEN_PORTS", "22,80,443,6379").split(",") if p]
    return create_app(ListenerManager(reserved={control_port}), initial)
