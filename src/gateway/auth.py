"""Registering with an invite, logging in and out, and who is asking."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from gateway.db import Invite, Login, User, now
from gateway.errors import Problem
from gateway.security import digest, new_token
from gateway.services import Services, services

router = APIRouter(prefix="/api", tags=["account"])

COOKIE = "seawall_login"
Username = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{2,31}$")]
Password = Annotated[str, StringConstraints(min_length=10, max_length=200)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Registration(Body):
    invite: str = Field(max_length=100)
    username: Username
    password: Password


class Credentials(Body):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)
    token: bool = False  # also return the token, for programs that keep no cookies


class PasswordChange(Body):
    old: str = Field(max_length=200)
    new: Password


class Confirmation(Body):
    password: str = Field(max_length=200)


# --- who is asking ------------------------------------------------------------------------------


def _token(request: Request) -> str | None:
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and given:
        return given.strip()
    cookie = request.cookies.get(COOKIE)
    if cookie and request.method not in ("GET", "HEAD"):
        _refuse_other_sites(request)
    return cookie


def _refuse_other_sites(request: Request) -> None:
    """A browser sends the cookie along even when another site's page makes the request (CSRF).

    Browsers say where a request comes from; one that does not say is not from our own page.
    """
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "same-origin":
        return
    if origin and urlsplit(origin).netloc == request.headers.get("host"):
        return
    raise Problem(403, "other_site", "this request does not come from the gateway's own page")


async def current_user(request: Request, s: Services = Depends(services)) -> User:
    token = _token(request)
    if token:
        async with s.db.begin() as db:
            user = await db.scalar(
                select(User).join(Login, Login.user_id == User.id)
                .where(Login.token_hash == digest(token), Login.expires_at > now(), User.blocked.is_(False))
            )
        if user is not None:
            s.requests.take(user.id)
            return user
    raise Problem(401, "not_logged_in", "log in first")


Me = Annotated[User, Depends(current_user)]


def _limit_attempts(request: Request, s: Services) -> None:
    s.attempts.take(request.client.host if request.client else "?")


# --- accounts -----------------------------------------------------------------------------------


@router.post("/register", status_code=201)
async def register(body: Registration, request: Request, s: Services = Depends(services)) -> dict[str, str]:
    _limit_attempts(request, s)
    password_hash = await s.passwords.hash(body.password)
    try:
        async with s.db.begin() as db:
            # Locks the row: of two people with the same code, the second waits here and finds it used.
            invite = await db.scalar(
                select(Invite).where(Invite.code_hash == digest(body.invite.strip())).with_for_update()
            )
            if invite is None or invite.used_at is not None or invite.expires_at <= now():
                raise Problem(403, "bad_invite", "the invite code is wrong, used or expired")
            user = User(username=body.username, password_hash=password_hash)
            db.add(user)
            await db.flush()
            invite.used_by, invite.used_at = user.id, now()
    except IntegrityError as exc:
        raise Problem(409, "username_taken", "this name is taken; the invite is still good") from exc
    return {"username": body.username}


@router.post("/login")
async def login(body: Credentials, request: Request, response: Response, s: Services = Depends(services)) -> dict[str, str]:
    _limit_attempts(request, s)
    username = body.username.strip().lower()
    async with s.db.begin() as db:
        user = await db.scalar(select(User).where(User.username == username))
    if not await s.passwords.matches(body.password, user.password_hash if user else None) or user is None or user.blocked:
        raise Problem(401, "bad_credentials", "wrong name or password")
    token, lifetime = new_token(), timedelta(days=s.settings.login_days)
    async with s.db.begin() as db:
        await db.execute(delete(Login).where(Login.user_id == user.id, Login.expires_at <= now()))
        db.add(Login(token_hash=digest(token), user_id=user.id, expires_at=now() + lifetime))
    # HttpOnly: scripts in the page cannot read it. Lax: other sites' forms do not send it.
    response.set_cookie(
        COOKIE, token, max_age=int(lifetime.total_seconds()), httponly=True, samesite="lax", secure=s.settings.cookie_secure
    )
    return {"username": user.username, **({"token": token} if body.token else {})}


@router.post("/logout", status_code=204)
async def logout(request: Request, me: Me, response: Response, s: Services = Depends(services)) -> None:
    async with s.db.begin() as db:
        await db.execute(delete(Login).where(Login.token_hash == digest(_token(request) or "")))
    response.delete_cookie(COOKIE)


@router.get("/me")
async def who_am_i(me: Me) -> dict[str, str]:
    return {"username": me.username, "since": me.created_at.isoformat() + "Z"}


@router.post("/me/password", status_code=204)
async def change_password(body: PasswordChange, request: Request, me: Me, s: Services = Depends(services)) -> None:
    """Changes the password and logs out everywhere else."""
    _limit_attempts(request, s)
    if not await s.passwords.matches(body.old, me.password_hash):
        raise Problem(403, "bad_credentials", "the old password is wrong")
    changed = await s.passwords.hash(body.new)
    async with s.db.begin() as db:
        (await db.get_one(User, me.id)).password_hash = changed
        await db.execute(
            delete(Login).where(Login.user_id == me.id, Login.token_hash != digest(_token(request) or ""))
        )


async def _set_blocked(s: Services, user_id: int, blocked: bool) -> None:
    async with s.db.begin() as db:
        (await db.get_one(User, user_id)).blocked = blocked


@router.delete("/me", status_code=204)
async def delete_account(body: Confirmation, request: Request, me: Me, response: Response, s: Services = Depends(services)) -> None:
    """Deletes the account with its containers, files, conversations and key. There is no way back."""
    _limit_attempts(request, s)
    if not await s.passwords.matches(body.password, me.password_hash):
        raise Problem(403, "bad_credentials", "the password is wrong")
    await _set_blocked(s, me.id, True)  # so that no request opens the room again meanwhile
    try:
        await s.rooms.delete(me.id)
    except BaseException:
        await _set_blocked(s, me.id, False)  # nothing was deleted: let them try again
        raise
    async with s.db.begin() as db:
        await db.execute(delete(User).where(User.id == me.id))
    response.delete_cookie(COOKIE)
