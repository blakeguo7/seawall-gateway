"""What users set for themselves: their model and API key, and the sites their agent may reach."""

from __future__ import annotations

import logging
import re
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends
from pydantic import Field, SecretStr, StringConstraints
from sqlalchemy import delete, select

from gateway.auth import Body, Me
from gateway.db import ModelKey, Site
from gateway.errors import Problem
from gateway.rooms import key_binding
from gateway.services import Services, services

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["settings"])

KEY = re.compile(r"[!-~]{8,300}")  # visible ASCII: it goes into a header and an environment variable
HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
INTERNAL = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".arpa")
MAX_SITES = 20


class KeyIn(Body):
    provider: str = Field(max_length=32)
    model: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")]
    key: SecretStr | None = None  # left out to change only the model


class SitesIn(Body):
    hosts: list[str] = Field(max_length=MAX_SITES)


@router.get("/providers")
async def list_providers(me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    return {"providers": [
        {"id": id_, "name": p.name, "example_model": p.example_model} for id_, p in s.providers.items()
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
    provider = s.providers.get(body.provider)
    if provider is None:
        raise Problem(422, "unknown_provider", f"choose one of: {', '.join(s.providers)}")
    secret = body.key.get_secret_value().strip() if body.key is not None else None
    if secret is not None:
        if not KEY.fullmatch(secret):
            raise Problem(422, "bad_key", "this does not look like an API key")
        await try_key(s.http, provider.name, provider.check_url, secret)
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


async def try_key(http: httpx.AsyncClient, name: str, url: str, secret: str) -> None:
    """Ask the provider for its list of models, which costs nothing, to see whether the key works."""
    try:
        answer = await http.get(url, headers={"Authorization": f"Bearer {secret}"}, timeout=15)
    except httpx.HTTPError as exc:
        log.warning("cannot reach %s to try a key: %s", name, type(exc).__name__)
        raise Problem(502, "provider_unreachable", f"{name} does not answer; try again later") from exc
    if answer.status_code in (401, 403):
        raise Problem(422, "key_refused", f"{name} does not accept this key")
    if answer.status_code != 200:
        raise Problem(502, "provider_unreachable", f"{name} answered with an error ({answer.status_code}); try again later")


# --- sites --------------------------------------------------------------------------------------


def clean_host(host: str) -> str:
    """A whole public host name. The gate checks its address again, each time it is used."""
    host = host.strip().lower().rstrip(".")
    if not HOST.fullmatch(host) or host.endswith(INTERNAL):
        raise Problem(422, "bad_host", f"not the name of a public site: {host[:80]!r} (write it like docs.python.org)")
    return host


@router.get("/sites")
async def list_sites(me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    async with s.db.begin() as db:
        return {"hosts": list(await db.scalars(select(Site.host).where(Site.user_id == me.id).order_by(Site.host)))}


@router.put("/sites")
async def save_sites(body: SitesIn, me: Me, s: Services = Depends(services)) -> dict[str, Any]:
    """Replace the whole list."""
    hosts = sorted({clean_host(host) for host in body.hosts})
    async with s.rooms.changing(me.id), s.db.begin() as db:
        await db.execute(delete(Site).where(Site.user_id == me.id))
        db.add_all(Site(user_id=me.id, host=host) for host in hosts)
    return {"hosts": hosts}
