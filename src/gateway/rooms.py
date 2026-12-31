"""Opening and closing users' rooms: when, and for whom there is space. The keeper does the work.

A *room* is one user's Seawall with its gate and its files. It opens with the user's first request,
closes when nobody has used it for a while, and keeps its files either way.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol

import httpx
from sqlalchemy import select, update

from gateway.config import Provider, Settings
from gateway.db import Database, ModelKey, RoomRecord, Site, User, now
from gateway.errors import Problem
from gateway.security import SealError, Vault

log = logging.getLogger(__name__)


def key_binding(user_id: int, provider: str) -> str:
    """What a stored API key is bound to: it opens for this user and this provider only."""
    return f"model-key:{user_id}:{provider}"


class KeeperError(Exception):
    """The keeper could not do what it was asked."""


class Keeper(Protocol):
    """The program that may start and stop containers (see ``src/keeper``)."""

    async def open(self, user_id: int, spec: dict[str, Any]) -> str: ...  # the room's address
    async def close(self, user_id: int) -> None: ...
    async def delete(self, user_id: int) -> None: ...
    async def list(self) -> dict[int, str]: ...  # the open rooms: user id -> address


class HttpKeeper:
    def __init__(self, url: str, token: str) -> None:
        self._http = httpx.AsyncClient(
            base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=120, trust_env=False
        )

    async def _ask(self, method: str, path: str, body: Any = None) -> Any:
        try:
            answer = await self._http.request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise KeeperError(f"the keeper does not answer: {type(exc).__name__}") from exc
        if answer.status_code >= 300:
            raise KeeperError(f"{method} {path}: {answer.status_code} {answer.text[:300]}")
        return answer.json() if answer.content else None

    async def open(self, user_id: int, spec: dict[str, Any]) -> str:
        return str((await self._ask("POST", f"/rooms/{user_id}/open", spec))["address"])

    async def close(self, user_id: int) -> None:
        await self._ask("POST", f"/rooms/{user_id}/close")

    async def delete(self, user_id: int) -> None:
        await self._ask("DELETE", f"/rooms/{user_id}")

    async def list(self) -> dict[int, str]:
        return {room["user_id"]: room["address"] for room in (await self._ask("GET", "/rooms"))["rooms"]}

    async def aclose(self) -> None:
        await self._http.aclose()


@dataclass(eq=False)
class Room:
    user_id: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # opening, closing and changing take turns
    address: str | None = None  # None: closed
    requests: int = 0  # being answered now
    watchers: int = 0  # event streams open now
    last_used: float = field(default_factory=time.monotonic)

    def quiet_for(self) -> float:
        """Seconds since the last request ended. Watching alone does not count as use."""
        return 0.0 if self.requests else time.monotonic() - self.last_used


class Visit:
    """One request inside a room. The room stays open until ``leave`` is called."""

    def __init__(self, room: Room, address: str, token: str, *, watching: bool) -> None:
        self.address, self.token = address, token
        self._room, self._watching, self._left = room, watching, False
        if watching:
            room.watchers += 1
        else:
            room.requests += 1

    def leave(self) -> None:
        if self._left:
            return
        self._left = True
        if self._watching:
            self._room.watchers -= 1
        else:
            self._room.requests -= 1
            self._room.last_used = time.monotonic()

    def mark_broken(self) -> None:
        """Seawall did not answer: have the keeper look after the room before the next request."""
        if self._room.address == self.address:
            self._room.address = None


class Rooms:
    def __init__(
        self, settings: Settings, db: Database, vault: Vault, providers: dict[str, Provider],
        keeper: Keeper, http: httpx.AsyncClient,
    ) -> None:
        self._settings, self._db, self._vault = settings, db, vault
        self._providers, self._keeper, self._http = providers, keeper, http
        self._rooms: dict[int, Room] = {}
        self._space = asyncio.Lock()  # one at a time looks for a free place and takes it
        self._places: set[int] = set()  # users whose room is open or on its way
        self._sweeper: asyncio.Task[None] | None = None

    # --- life cycle -----------------------------------------------------------------------------

    async def start(self) -> None:
        """Find the rooms that were open when the gateway stopped, and begin closing idle ones."""
        for user_id, address in (await self._keeper.list()).items():
            self._room(user_id).address = address
            self._places.add(user_id)
        self._sweeper = asyncio.create_task(self._sweep_for_ever(), name="sweeper")

    async def stop(self) -> None:
        """The rooms stay open: a restart of the gateway interrupts nobody's work."""
        if self._sweeper is not None:
            self._sweeper.cancel()
            await asyncio.wait({self._sweeper})

    def _room(self, user_id: int) -> Room:
        return self._rooms.setdefault(user_id, Room(user_id))

    # --- going in -------------------------------------------------------------------------------

    async def enter(self, user_id: int, *, watching: bool = False) -> Visit:
        """Open the user's room if need be. The caller must ``leave`` the visit."""
        room, most = self._room(user_id), self._settings.streams_per_user
        async with room.lock:
            if watching and room.watchers >= most:
                raise Problem(429, "too_many_streams", f"at most {most} event streams at once", retry_after=5)
            address = room.address or await self._open(room)
            return Visit(room, address, self._vault.room_token(user_id), watching=watching)

    async def _open(self, room: Room) -> str:
        spec = await self._spec(room.user_id)
        await self._take_place(room.user_id)
        try:
            room.address = await self._keeper.open(room.user_id, spec)
        except BaseException as exc:
            self._places.discard(room.user_id)
            if isinstance(exc, KeeperError):
                log.error("cannot open the room of user %d: %s", room.user_id, exc)
                raise Problem(503, "room_failed", "your room could not be opened; try again shortly", retry_after=10) from exc
            raise
        room.last_used = time.monotonic()
        async with self._db.begin() as db:
            await db.merge(RoomRecord(user_id=room.user_id, opened_at=now(), closed_at=None))
        log.info("opened the room of user %d (%d of %d)", room.user_id, len(self._places), self._settings.max_open_rooms)
        return room.address

    async def _spec(self, user_id: int) -> dict[str, Any]:
        async with self._db.begin() as db:
            key = await db.get(ModelKey, user_id)
            network = await db.scalar(select(User.network).where(User.id == user_id))
            sites = list(await db.scalars(select(Site.host).where(Site.user_id == user_id).order_by(Site.host)))
        if key is None or key.provider not in self._providers:
            raise Problem(409, "no_key", "save an API key for a model first")
        try:
            secret = self._vault.open(key.sealed_key, bound_to=key_binding(user_id, key.provider))
        except SealError as exc:
            log.error("the stored key of user %d cannot be opened", user_id)
            raise Problem(409, "no_key", "your API key can no longer be read; please save it again") from exc
        provider = self._providers[key.provider]
        return {
            "server_token": self._vault.room_token(user_id),
            "model_api": provider.api,
            "model_base_url": provider.base_url,
            "model_name": key.model,
            "model_api_key": secret,
            "network": network,
            "sites": sites if network == "list" else [],
        }

    async def _take_place(self, user_id: int) -> None:
        async with self._space:
            if user_id not in self._places and len(self._places) >= self._settings.max_open_rooms:
                if not await self._make_place():
                    raise Problem(503, "all_rooms_taken", "all places are taken right now; try again in a few minutes", retry_after=60)
            self._places.add(user_id)

    async def _make_place(self) -> bool:
        """Close the room that has been unused longest, if that is long enough."""
        candidates = [self._rooms[user_id] for user_id in self._places if user_id in self._rooms]
        for room in sorted(candidates, key=Room.quiet_for, reverse=True):
            if room.lock.locked() or room.quiet_for() < self._settings.evict_minutes * 60:
                continue
            async with room.lock:
                if room.requests == 0 and not await self._working(room) and await self._close(room):
                    return True
        return False

    # --- closing --------------------------------------------------------------------------------

    async def _working(self, room: Room) -> bool:
        """Whether a task is running or waiting in the room."""
        if room.address is None:
            return False
        try:
            answer = await self._http.get(
                f"{room.address}/v1/status", timeout=10,
                headers={"Authorization": f"Bearer {self._vault.room_token(room.user_id)}"},
            )
            status = answer.raise_for_status().json()
            return bool(status["running"] or status["queued"])
        except (httpx.HTTPError, ValueError, KeyError):
            return False  # it does not answer: nothing is lost by closing it

    async def _close(self, room: Room) -> bool:
        try:
            await self._keeper.close(room.user_id)
        except KeeperError as exc:
            log.error("cannot close the room of user %d: %s", room.user_id, exc)
            return False
        room.address = None
        self._places.discard(room.user_id)
        async with self._db.begin() as db:
            await db.execute(update(RoomRecord).where(RoomRecord.user_id == room.user_id).values(closed_at=now()))
        log.info("closed the room of user %d", room.user_id)
        return True

    @contextlib.asynccontextmanager
    async def changing(self, user_id: int) -> AsyncIterator[None]:
        """Change what a room is made from. It is closed first, and opens again with the new settings."""
        room = self._room(user_id)
        async with room.lock:
            if await self._working(room):
                raise Problem(409, "busy", "a task is running; wait for it to end or stop it, then try again")
            if user_id in self._places and not await self._close(room):
                raise Problem(503, "room_failed", "your room could not be closed; try again shortly", retry_after=10)
            yield

    async def delete(self, user_id: int) -> None:
        """Remove the room with everything in it, whatever is running."""
        room = self._room(user_id)
        async with room.lock:
            try:
                await self._keeper.delete(user_id)
            except KeeperError as exc:
                log.error("cannot delete the room of user %d: %s", user_id, exc)
                raise Problem(503, "room_failed", "your files could not be deleted; try again shortly", retry_after=10) from exc
            room.address = None
            self._places.discard(user_id)
            self._rooms.pop(user_id, None)

    async def sweep(self) -> None:
        """Close the rooms nobody has used for a while: no request, nobody watching, no task running."""
        for user_id in tuple(self._places):
            room = self._room(user_id)
            if room.lock.locked() or room.watchers or room.quiet_for() < self._settings.idle_minutes * 60:
                continue
            async with room.lock:
                if room.requests or room.watchers:
                    continue
                if await self._working(room):
                    room.last_used = time.monotonic()  # the wait begins when the task has ended
                else:
                    await self._close(room)

    async def _sweep_for_ever(self) -> None:
        while True:
            await asyncio.sleep(min(60.0, self._settings.idle_minutes * 60 / 4))
            try:
                await self.sweep()
            except Exception:
                log.exception("looking for idle rooms failed; trying again later")

    def open_rooms(self) -> int:
        return len(self._places)
