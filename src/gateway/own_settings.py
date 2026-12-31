"""What users set for themselves: their model and API key, and how far their agent gets on the web."""

from __future__ import annotations

import logging
import re
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from gateway.auth import Body, Me
from gateway.config import Provider
from gateway.db import ModelKey, Site, User
from gateway.errors import Problem
from gateway.rooms import key_binding
from gateway.security import SealError
from gateway.services import Services, services

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["settings"])

KEY = re.compile(r"[!-~]{8,300}")  # visible ASCII: it goes into a header and an environment variable
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
INTERNAL = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".arpa")
MAX_SITES = 20
WRONG_PLACE = re.compile(r"country|region|request not allowed", re.IGNORECASE)  # in OpenAI's and Anthropic's words


class KeyIn(Body):
    provider: str = Field(max_length=32)
    model: Annotated[str, StringConstraints(strip_whitespace=True, pattern=f"^{MODEL.pattern}$")]
    key: SecretStr | None = None  # left out to change only the model


class ModelsIn(Body):
    provider: str = Field(max_length=32)
    key: SecretStr | None = None  # left out to use the one that is stored


class NetworkIn(Body):
    mode: Literal["open", "list"]
    hosts: list[str] | None = Field(default=None, max_length=MAX_SITES)  # left out: the list stays as it is


@router.get("/providers")
async def list_providers(me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    return {"providers": [
        {"id": id_, "name": p.name, "example_model": p.example_model, "key_url": p.key_url} for id_, p in s.providers.items()
    ]}


# --- the API key --------------------------------------------------------------------------------


def _shown(row: ModelKey | None) -> dict[str, Any]:
    """Never the key itself: once stored, it is only ever given to the user's own container."""
    if row is None:
        return {"key": None}
    return {"key": {"provider": row.provider, "model": row.model, "last4": row.last4, "updated_at": row.updated_at.isoformat() + "Z"}}


@router.get("/key")
async def show_key(me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    async with s.db.begin() as db:
        return _shown(await db.get(ModelKey, me.id))


@router.put("/key")
async def save_key(body: KeyIn, me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    provider, secret = _provider(s, body.provider), _given_key(body.key)
    if secret is not None:
        await try_key(s.http, provider, secret)
    async with s.rooms.changing(me.id), s.db.begin() as db:
        row = await db.get(ModelKey, me.id, with_for_update=True)
        if secret is None:
            if row is None or row.provider != body.provider:
                raise Problem(422, "key_needed", "a key for this provider is needed")
            row.model = body.model
        else:
            fields = {
                "provider": body.provider, "model": body.model, "last4": secret[-4:],
                "sealed_key": s.vault.seal(secret, bound_to=key_binding(me.id, body.provider)),
            }
            if row is None:
                row = ModelKey(user_id=me.id, **fields)
                db.add(row)
            for name, value in fields.items():
                setattr(row, name, value)
        await db.flush()
        return _shown(row)


@router.delete("/key", status_code=204)
async def delete_key(me: Me, s: Services = Depends(services)) -> None:
    async with s.rooms.changing(me.id), s.db.begin() as db:
        await db.execute(delete(ModelKey).where(ModelKey.user_id == me.id))


@router.post("/models")
async def list_models(body: ModelsIn, me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    """The models a key can use, by the provider's own account, so that nobody has to know their names."""
    provider, secret = _provider(s, body.provider), _given_key(body.key)
    if secret is None:
        async with s.db.begin() as db:
            row = await db.get(ModelKey, me.id)
        if row is None or row.provider != body.provider:
            raise Problem(422, "key_needed", "a key for this provider is needed")
        try:
            secret = s.vault.open(row.sealed_key, bound_to=key_binding(me.id, row.provider))
        except SealError as exc:
            raise Problem(409, "no_key", "your API key can no longer be read; please save it again") from exc
    return {"models": await try_key(s.http, provider, secret)}


def _provider(s: Services, name: str) -> Provider:
    if name not in s.providers:
        raise Problem(422, "unknown_provider", f"choose one of: {', '.join(s.providers)}")
    return s.providers[name]


def _given_key(key: SecretStr | None) -> str | None:
    if key is None:
        return None
    secret = key.get_secret_value().strip()
    if not KEY.fullmatch(secret):
        raise Problem(422, "bad_key", "this does not look like an API key")
    return secret


async def try_key(http: httpx.AsyncClient, provider: Provider, secret: str) -> list[str]:
    """Ask the provider for its list of models, which costs nothing, to see whether the key works."""
    name = provider.name
    try:
        answer = await http.get(provider.check_url, headers={**provider.headers, "Authorization": f"Bearer {secret}"}, timeout=15)
    except httpx.HTTPError as exc:
        log.warning("cannot reach %s to try a key: %s", name, type(exc).__name__)
        raise Problem(502, "provider_unreachable", f"{name} does not answer; try again later") from exc
    if answer.status_code == 403 and WRONG_PLACE.search(answer.text):
        raise Problem(502, "region_refused", f"{name} does not serve the region this server is in")
    if answer.status_code in (401, 403):
        raise Problem(422, "key_refused", f"{name} does not accept this key")
    if answer.status_code != 200:
        raise Problem(502, "provider_unreachable", f"{name} answered with an error ({answer.status_code}); try again later")
    try:
        found = [model["id"] for model in answer.json()["data"]]
    except (ValueError, KeyError, TypeError):
        return []  # the key works; the list is only a help
    usable = re.compile(provider.usable_models)
    return sorted(id_ for id_ in found if isinstance(id_, str) and MODEL.fullmatch(id_) and usable.match(id_))[:500]


# --- the web ------------------------------------------------------------------------------------


def clean_host(host: str) -> str:
    """A whole public host name. The gate checks its address again, each time it is used."""
    host = host.strip().lower().rstrip(".")
    if not HOST.fullmatch(host) or host.endswith(INTERNAL):
        raise Problem(422, "bad_host", f"not the name of a public site: {host[:80]!r} (write it like docs.python.org)")
    return host


async def _network(db: AsyncSession, user_id: int) -> dict[str, Any]:
    hosts = await db.scalars(select(Site.host).where(Site.user_id == user_id).order_by(Site.host))
    return {"mode": (await db.get_one(User, user_id)).network, "hosts": list(hosts)}


@router.get("/network")
async def show_network(me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    async with s.db.begin() as db:
        return await _network(db, me.id)


@router.put("/network")
async def save_network(body: NetworkIn, me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    """``open`` is every public website, ``list`` the usual few and ``hosts`` (the whole list each time)."""
    hosts = None if body.hosts is None else sorted({clean_host(host) for host in body.hosts})
    async with s.rooms.changing(me.id), s.db.begin() as db:
        (await db.get_one(User, me.id)).network = body.mode
        if hosts is not None:
            await db.execute(delete(Site).where(Site.user_id == me.id))
            db.add_all(Site(user_id=me.id, host=host) for host in hosts)
        await db.flush()
        return await _network(db, me.id)
