"""The gateway against a real MySQL (in a container of its own) with a stand-in keeper and Seawall."""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import socket
import subprocess
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from gateway.app import create_app
from gateway.config import Settings
from gateway.db import Base, Database, Invite, now
from gateway.rooms import KeeperError
from gateway.security import digest

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery"
GOOD_KEY = "sk-good-0123456789-WXYZ"


def pytest_collection_modifyitems(items):
    if shutil.which("docker") is None or subprocess.run(["docker", "info"], capture_output=True).returncode:
        for item in items:
            item.add_marker(pytest.mark.skip(reason="needs Docker, for MySQL"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def database_url():
    name, port = f"gateway-test-{secrets.token_hex(4)}", free_port()
    subprocess.run([
        "docker", "run", "-d", "--rm", "--name", name, "--tmpfs", "/var/lib/mysql", "-p", f"127.0.0.1:{port}:3306",
        "-e", "MYSQL_ROOT_PASSWORD=test", "-e", "MYSQL_DATABASE=gateway", "mysql:8.4",
        "--performance-schema=OFF", "--innodb-buffer-pool-size=64M", "--skip-log-bin",
    ], check=True, capture_output=True)
    try:
        probe = ["docker", "exec", name, "mysql", "-h127.0.0.1", "-uroot", "-ptest", "-e", "select 1", "gateway"]
        deadline = time.monotonic() + 90
        while subprocess.run(probe, capture_output=True).returncode:
            assert time.monotonic() < deadline, "MySQL did not start"
            time.sleep(0.2)
        url = f"mysql+asyncmy://root:test@127.0.0.1:{port}/gateway"
        # The tables come from the migrations, as they do in production.
        subprocess.run([str(ROOT / ".venv/bin/alembic"), "upgrade", "head"], cwd=ROOT, check=True,
                       env={"GATEWAY_DATABASE_URL": url, "PATH": "/usr/bin:/bin"}, capture_output=True)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@asynccontextmanager
async def served(app: Any):
    """The app on a real socket, which streaming needs. Yields its address."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    while not server.started:
        assert not task.done(), "the server did not start"
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


class FakeSeawall:
    """One user's Seawall: says who it is, and repeats what it was sent."""

    def __init__(self, user_id: int, token: str) -> None:
        self.user_id, self.token = user_id, token
        self.running = 0
        self.seen: list[dict[str, Any]] = []
        self.release = asyncio.Event()
        self.stream_closed = asyncio.Event()

    async def anything(self, request: Request):
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return JSONResponse({"error": {"code": "unauthorized"}}, 401)
        body = await request.body()
        path = request.url.path
        if path == "/v1/status":
            return JSONResponse({"running": self.running, "queued": 0})
        self.seen.append({"method": request.method, "path": path, "query": request.url.query,
                          "headers": dict(request.headers), "body": body})
        if path.endswith("/events"):
            return StreamingResponse(self.events(), media_type="text/event-stream")
        return JSONResponse({"room_of": self.user_id, "got": body.decode("latin-1")}, 200,
                            {"X-Internal": "secret", "Content-Disposition": "attachment"})

    async def events(self):
        try:
            yield b"event: first\ndata: {}\n\n"
            await self.release.wait()
            yield b"event: last\ndata: {}\n\n"
        finally:
            self.stream_closed.set()


class FakeKeeper:
    """Opens rooms by starting a ``FakeSeawall`` on a port of this machine."""

    def __init__(self) -> None:
        self.rooms: dict[int, FakeSeawall] = {}
        self.addresses: dict[int, str] = {}
        self.specs: dict[int, dict[str, Any]] = {}
        self.log: list[tuple[str, int]] = []
        self.broken = False
        self.delay = 0.0
        self._servers: dict[int, Any] = {}

    async def open(self, user_id: int, spec: dict[str, Any]) -> str:
        self.log.append(("open", user_id))
        await asyncio.sleep(self.delay)
        if self.broken:
            raise KeeperError("out of order")
        await self._stop(user_id)
        room = FakeSeawall(user_id, spec["server_token"])
        server = served(Starlette(routes=[Route("/{path:path}", room.anything, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])]))
        self.addresses[user_id] = await server.__aenter__()
        self.rooms[user_id], self.specs[user_id], self._servers[user_id] = room, spec, server
        return self.addresses[user_id]

    async def close(self, user_id: int) -> None:
        self.log.append(("close", user_id))
        if self.broken:
            raise KeeperError("out of order")
        await self._stop(user_id)

    async def delete(self, user_id: int) -> None:
        self.log.append(("delete", user_id))
        if self.broken:
            raise KeeperError("out of order")
        await self._stop(user_id)

    async def list(self) -> dict[int, str]:
        return dict(self.addresses)

    async def _stop(self, user_id: int) -> None:
        self.addresses.pop(user_id, None)
        room, server = self.rooms.pop(user_id, None), self._servers.pop(user_id, None)
        if server is not None:
            room.release.set()
            await server.__aexit__(None, None, None)

    async def stop_all(self) -> None:
        for user_id in tuple(self._servers):
            await self._stop(user_id)


PICKY_MODELS = ["gpt-6.2-sol", "gpt-10-x", "gpt-4o", "gpt-6-realtime", "gpt-5-chat-latest", "gpt-image-2", "o3", "text-embedding-3", "whisper-1"]


async def provider(request: Request):
    """A model provider that knows one good key."""
    given = request.headers.get("authorization")
    if request.url.path == "/down/models":
        return JSONResponse({}, 500)
    if request.url.path == "/elsewhere/models":
        return JSONResponse({"error": {"message": "Country, region, or territory not supported"}}, 403)
    if given != f"Bearer {GOOD_KEY}":
        return JSONResponse({}, 401)
    if request.url.path == "/picky/models":
        if request.headers.get("x-version") != "7":
            return JSONResponse({}, 400)
        return JSONResponse({"data": [{"id": id_} for id_ in PICKY_MODELS]})
    return JSONResponse({"data": [{"id": "m-2"}, {"id": "m-1"}, {"id": "not a model name"}, {"id": 7}]})


class Gateway:
    """A running gateway, and ways to get at it from both sides."""

    def __init__(self, url: str, app: Any, keeper: FakeKeeper, db: Database) -> None:
        self.url, self.app, self.keeper, self.db = url, app, keeper, db
        self._clients: list[httpx.AsyncClient] = []

    @property
    def rooms(self):
        return self.app.state.services.rooms

    def client(self, token: str | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        client = httpx.AsyncClient(base_url=self.url, headers=headers, trust_env=False, timeout=20)
        self._clients.append(client)
        return client

    async def invite(self, *, days: float = 1) -> str:
        code = secrets.token_hex(10)
        async with self.db.begin() as db:
            db.add(Invite(code_hash=digest(code), expires_at=now() + timedelta(days=days)))
        return code

    async def user(self, name: str, *, key: bool = True) -> httpx.AsyncClient:
        """Someone who has registered, logged in and (unless told otherwise) saved an API key."""
        anyone = self.client()
        body = {"invite": await self.invite(), "username": name, "password": PASSWORD}
        assert (await anyone.post("/api/register", json=body)).status_code == 201
        answer = await anyone.post("/api/login", json={"username": name, "password": PASSWORD, "token": True})
        client = self.client(answer.json()["token"])
        if key:
            saved = await client.put("/api/key", json={"provider": "test", "model": "m-1", "key": GOOD_KEY})
            assert saved.status_code == 200, saved.text
        return client

    async def close(self) -> None:
        for client in self._clients:
            await client.aclose()


@pytest.fixture
async def make_gateway(database_url, tmp_path):
    db = Database(database_url)
    async with db.engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            await connection.execute(table.delete())
    opened: list[Any] = []
    async with served(Starlette(routes=[Route("/{path:path}", provider)])) as provider_url:
        shipped = json.loads(Settings.model_fields["providers_file"].default.read_text())
        providers = tmp_path / "providers.json"
        providers.write_text(json.dumps({
            "test": {"name": "Test", "base_url": f"{provider_url}/v1", "example_model": "m-1"},
            "other": {"name": "Other", "base_url": f"{provider_url}/v1", "example_model": "m-1"},
            "picky": {"name": "Picky", "base_url": f"{provider_url}/picky", "example_model": "m-1", "api": "openai-responses",
                      "headers": {"x-version": "7"}, "usable_models": shipped["openai"]["usable_models"]},
            "elsewhere": {"name": "Elsewhere", "base_url": f"{provider_url}/elsewhere", "example_model": "m-1"},
            "down": {"name": "Down", "base_url": f"{provider_url}/down", "example_model": "m-1"},
        }))

        async def make(*, keeper: FakeKeeper | None = None, **changes: Any) -> Gateway:
            keeper = keeper or FakeKeeper()
            fields: dict[str, Any] = dict(
                database_url=database_url, master_keys={1: b"k" * 32}, keeper_token="t" * 20, providers_file=providers,
                web_dir=tmp_path / "no-page",
                cookie_secure=False, requests_per_minute=10_000, messages_per_minute=10_000, attempts_per_minute=10_000,
            )
            app = create_app(Settings(**{**fields, **changes}), keeper=keeper)
            server = served(app)
            gateway = Gateway(await server.__aenter__(), app, keeper, db)
            opened.append((server, gateway))
            return gateway

        yield make
        for server, gateway in reversed(opened):
            await gateway.close()
            await gateway.keeper.stop_all()
            await server.__aexit__(None, None, None)
    await db.close()


@pytest.fixture
async def gateway(make_gateway) -> Gateway:
    return await make_gateway()


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]
