"""The keeper's small HTTP interface. Only the gateway can reach it, and only with the token.

It exists so that the gateway, which faces the internet, does not need Docker's socket: whoever has
that socket owns the machine. The keeper can do four things with containers it makes itself, and
takes nothing else from the gateway: no image, no command, no mount.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

from keeper.rooms import RoomKeeper, RoomLimits, RoomSpec, check_images

log = logging.getLogger(__name__)


class Settings(RoomLimits, BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KEEPER_")

    token: str = Field(min_length=16)


Word = StringConstraints(pattern=r"^[!-~]+$", max_length=512)  # visible ASCII, no spaces


class SpecIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_token: Annotated[str, Word, Field(min_length=16)]
    model_api: Literal["openai-compatible", "openai-responses", "claude-api"]
    model_base_url: Annotated[str, Word, StringConstraints(pattern=r"^https?://")]
    model_name: Annotated[str, Word]
    model_api_key: Annotated[str, Word]
    network: Literal["open", "list"]
    sites: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]+$", max_length=253)]] = Field(max_length=20)


UserId = Annotated[int, Path(ge=1)]


def create_app(settings: Settings | None = None, rooms: RoomKeeper | None = None) -> FastAPI:
    settings = settings or Settings()  # type: ignore[call-arg]  # read from the environment
    keeper = rooms or RoomKeeper(settings)
    if rooms is None:
        check_images(keeper)

    async def only_the_gateway(request: Request) -> None:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, f"Bearer {settings.token}".encode()):
            raise HTTPException(401, "wrong token")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    guarded = [Depends(only_the_gateway)]

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/rooms", dependencies=guarded)
    async def list_rooms() -> dict[str, Any]:
        found = await asyncio.to_thread(keeper.list)
        return {"rooms": [{"user_id": user_id, "address": address} for user_id, address in found.items()]}

    @app.post("/rooms/{user_id}/open", dependencies=guarded)
    async def open_room(user_id: UserId, spec: SpecIn) -> dict[str, str]:
        try:
            return {"address": await asyncio.to_thread(keeper.open, user_id, RoomSpec(**spec.model_dump()))}
        except Exception as exc:
            log.exception("cannot open room %d", user_id)
            raise HTTPException(500, f"the room did not open: {type(exc).__name__}") from exc

    @app.post("/rooms/{user_id}/close", dependencies=guarded, status_code=204)
    async def close_room(user_id: UserId) -> None:
        await asyncio.to_thread(keeper.close, user_id)

    @app.delete("/rooms/{user_id}", dependencies=guarded, status_code=204)
    async def delete_room(user_id: UserId) -> None:
        await asyncio.to_thread(keeper.delete, user_id)

    return app
