"""The gateway: accounts in front, and behind it a closed-in Seawall for every user."""

from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway import auth, own_settings, proxy
from gateway.config import Settings
from gateway.db import Database
from gateway.errors import Problem
from gateway.limits import RateLimit
from gateway.rooms import HttpKeeper, Keeper, Rooms
from gateway.security import Passwords, Vault
from gateway.services import Services

log = logging.getLogger(__name__)

STATUS_LASTS = 15 * 60  # ops/watch.py writes every five minutes


def create_app(settings: Settings | None = None, *, keeper: Keeper | None = None) -> FastAPI:
    """``keeper`` replaces the real one in tests."""
    settings = settings or Settings()  # type: ignore[call-arg]  # read from the environment

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db, vault, providers = Database(settings.database_url), Vault(settings.master_keys), settings.providers()
        used_keeper = keeper or HttpKeeper(settings.keeper_url, settings.keeper_token)
        # No limit on connections (every event stream holds one), and no proxy from the environment.
        async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_connections=None)) as http:
            rooms = Rooms(settings, db, vault, providers, used_keeper, http)
            await rooms.start()
            app.state.services = Services(
                settings=settings, db=db, vault=vault, passwords=Passwords(), providers=providers, http=http, rooms=rooms,
                requests=RateLimit(settings.requests_per_minute), messages=RateLimit(settings.messages_per_minute),
                attempts=RateLimit(settings.attempts_per_minute),
            )
            try:
                yield
            finally:
                await rooms.stop()
                if isinstance(used_keeper, HttpKeeper):
                    await used_keeper.aclose()
                await db.close()

    app = FastAPI(
        title="Seawall gateway", lifespan=lifespan,
        docs_url="/docs" if settings.docs else None, redoc_url=None, openapi_url="/openapi.json" if settings.docs else None,
    )
    app.include_router(auth.router)
    app.include_router(own_settings.router)
    app.include_router(proxy.router)
    app.add_exception_handler(Problem, _problem)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(Exception, _unexpected)

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/notice", tags=["account"])
    async def notice() -> dict[str, str]:
        """What people agree to when they register, as Markdown. Empty if the operator has written nothing."""
        return {"text": settings.notice_file.read_text().strip() if settings.notice_file.is_file() else ""}

    @app.get("/api/status", include_in_schema=False)
    async def status() -> JSONResponse:
        """For whoever watches from outside: 200 when all is well, or 503 and what is not. No details."""
        problems = _problems_written_down(settings.status_file)
        try:
            async with app.state.services.db.begin() as db:
                await db.execute(text("SELECT 1"))
        except SQLAlchemyError:
            problems.append("database")
        return JSONResponse({"problems": problems}, 503 if problems else 200)

    if settings.web_dir.is_dir():
        app.mount("/", WebPage(directory=settings.web_dir, html=True))  # last: it takes every path that is left
    app.add_middleware(PrivateByDefault)
    return app


def _problems_written_down(file: Path | None) -> list[str]:
    if file is None:
        return []
    try:
        found = json.loads(file.read_text())
        return list(found["problems"]) if time.time() - found["at"] < STATUS_LASTS else ["watch"]
    except (OSError, ValueError, KeyError):
        return ["watch"]  # the one that should be writing it does not


class WebPage(StaticFiles):
    """The built web page (``web/``)."""

    # Scripts, styles and pictures from here only. That also covers what the agent writes: a picture in
    # its answer that lies on another server would tell that server whatever its address contains.
    POLICY = (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    )

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Content-Security-Policy"] = self.POLICY
        response.headers["Referrer-Policy"] = "no-referrer"
        # The build gives every file in assets/ a name that changes with its content.
        lasting = "/assets/" in str(args[0]).replace("\\", "/")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if lasting else "no-cache"
        return response


class PrivateByDefault:
    """Marks every answer as not to be stored by caches, nor taken for another type than it says."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_marked(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Cache-Control", "no-store")
                headers.setdefault("X-Content-Type-Options", "nosniff")
            await send(message)

        await self.app(scope, receive, send_marked if scope["type"] == "http" else send)


async def _problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Problem)
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse(exc.body(), exc.status, headers)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
    return JSONResponse(Problem(exc.status_code, code, str(exc.detail)).body(), exc.status_code, exc.headers)


async def _invalid(request: Request, exc: Exception) -> JSONResponse:
    """Says which field is wrong and why, but never repeats what was sent: it may be a password or a key."""
    assert isinstance(exc, RequestValidationError)
    where = [(".".join(str(part) for part in error["loc"][1:]) or "body", error["msg"]) for error in exc.errors()]
    return JSONResponse(Problem(422, "invalid_request", "; ".join(f"{name}: {why}" for name, why in where)).body(), 422)


async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled error in %s %s", request.method, request.url.path, exc_info=exc)
    return JSONResponse(Problem(500, "internal", "internal error").body(), 500)
