"""RFC 7807 problem+json errors.

Every error response has ``type``, ``title``, ``status`` and ``detail``; validation errors add
``errors`` with a field path per problem, so a client can fix a whole request in one go.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_JSON = "application/problem+json"


class FieldError(BaseModel):
    field: str
    message: str


class Problem(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    errors: list[FieldError] | None = None


class ProblemError(Exception):
    def __init__(
        self,
        status: int,
        title: str,
        detail: str,
        *,
        type_: str | None = None,
        errors: list[FieldError] | None = None,
    ):
        self.problem = Problem(
            type=type_ or f"/problems/{title.lower().replace(' ', '-')}",
            title=title,
            status=status,
            detail=detail,
            errors=errors,
        )


def _respond(problem: Problem) -> JSONResponse:
    return JSONResponse(
        problem.model_dump(exclude_none=True), status_code=problem.status, media_type=PROBLEM_JSON
    )


def _field_path(loc: tuple[Any, ...]) -> str:
    parts = [str(p) for p in loc if p != "body"]
    path = ""
    for p in parts:
        path += f"[{p}]" if p.isdigit() else (f".{p}" if path else p)
    return path or "body"


def install(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def _problem(_: Request, exc: ProblemError) -> JSONResponse:
        return _respond(exc.problem)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = []
        for e in exc.errors():
            msg = e["msg"]
            if e["type"] == "extra_forbidden":
                field = e["loc"][-1]
                msg = f"unknown field '{field}'"
                if field == "ports":
                    msg += "; custom port lists aren't supported, use 'profile': quick or deep"
            errors.append(FieldError(field=_field_path(tuple(e["loc"])), message=msg))
        return _respond(
            Problem(
                type="/problems/validation-error",
                title="Validation error",
                status=422,
                detail=f"{len(errors)} problem(s) in the request",
                errors=errors,
            )
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        title = {404: "Not found", 405: "Method not allowed"}.get(exc.status_code, "Error")
        return _respond(
            Problem(
                type=f"/problems/http-{exc.status_code}",
                title=title,
                status=exc.status_code,
                detail=str(exc.detail),
            )
        )
