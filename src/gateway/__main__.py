"""What the operator does by hand: ``python -m gateway invite``, ``block``, ``unblock``, ``set-password``."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from datetime import timedelta

from sqlalchemy import delete, select

from gateway.db import Database, Invite, Login, User, now
from gateway.security import Passwords, digest, new_token


async def invite(db: Database, count: int, days: float, note: str) -> None:
    async with db.begin() as session:
        for _ in range(count):
            code = new_token()[:20]
            session.add(Invite(code_hash=digest(code), note=note, expires_at=now() + timedelta(days=days)))
            print(code)


async def set_blocked(db: Database, username: str, blocked: bool) -> None:
    async with db.begin() as session:
        user = await _user(session, username)
        user.blocked = blocked
        await session.execute(delete(Login).where(Login.user_id == user.id))


async def set_password(db: Database, username: str, password: str) -> None:
    if len(password) < 10:
        sys.exit("a password has at least 10 characters")
    changed = await Passwords().hash(password)
    async with db.begin() as session:
        user = await _user(session, username)
        user.password_hash = changed
        await session.execute(delete(Login).where(Login.user_id == user.id))


async def _user(session, username: str) -> User:  # type: ignore[no-untyped-def]
    user = await session.scalar(select(User).where(User.username == username.lower()))
    if user is None:
        sys.exit(f"there is no user {username!r}")
    return user


async def run(args: argparse.Namespace) -> None:
    db = Database(os.environ["GATEWAY_DATABASE_URL"])
    try:
        if args.command == "invite":
            await invite(db, args.count, args.days, args.note)
        elif args.command == "set-password":
            await set_password(db, args.username, getpass.getpass("New password: "))
        else:
            await set_blocked(db, args.username, args.command == "block")
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m gateway")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("invite", help="print new invite codes; each lets one person register")
    new.add_argument("--count", type=int, default=1)
    new.add_argument("--days", type=float, default=14, help="how long they are good")
    new.add_argument("--note", default="", help="for whom, to remember it by")
    for name, text in (("block", "log a user out and keep them out"), ("unblock", "let them in again"),
                       ("set-password", "give a user who forgot it a new password")):
        commands.add_parser(name, help=text).add_argument("username")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
