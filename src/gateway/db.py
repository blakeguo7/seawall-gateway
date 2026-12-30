"""The tables, and the connection to MySQL. Changes to a table need a migration (``migrations/``)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import AsyncIterator

from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.dialects.mysql import DATETIME, VARBINARY
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

Moment = DATETIME(fsp=6)


def now() -> datetime:
    """The time in UTC, without a zone, as MySQL stores it."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


def owner(**options) -> Mapped[int]:
    """A column that names the user a row belongs to. The row goes when the user does."""
    return mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), **options)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(Moment, default=now)
    blocked: Mapped[bool] = mapped_column(default=False)
    # Where the agent may go: "open" is every public website, "list" only the usual few and ``Site``.
    network: Mapped[str] = mapped_column(String(8), default="open", server_default="open")


class Invite(Base):
    """A code that lets one person register. Only its hash is stored."""

    __tablename__ = "invites"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    note: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(Moment, default=now)
    expires_at: Mapped[datetime] = mapped_column(Moment)
    used_at: Mapped[datetime | None] = mapped_column(Moment)
    used_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))


class Login(Base):
    """Someone who is logged in. Only the token's hash is stored: a copy of the table logs nobody in."""

    __tablename__ = "logins"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = owner(index=True)
    created_at: Mapped[datetime] = mapped_column(Moment, default=now)
    expires_at: Mapped[datetime] = mapped_column(Moment, index=True)


class ModelKey(Base):
    """The user's own key for a model provider, encrypted (see ``security.Vault``)."""

    __tablename__ = "model_keys"

    user_id: Mapped[int] = owner(primary_key=True, autoincrement=False)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(100))
    sealed_key: Mapped[bytes] = mapped_column(VARBINARY(1024))
    last4: Mapped[str] = mapped_column(String(4))
    updated_at: Mapped[datetime] = mapped_column(Moment, default=now, onupdate=now)


class Site(Base):
    """A host the user's agent may reach although their network is a "list"."""

    __tablename__ = "sites"

    user_id: Mapped[int] = owner(primary_key=True, autoincrement=False)
    host: Mapped[str] = mapped_column(String(253), primary_key=True)


class RoomRecord(Base):
    """When a user's containers last ran. Whether they run now is for Docker to say, not for this table."""

    __tablename__ = "rooms"

    user_id: Mapped[int] = owner(primary_key=True, autoincrement=False)
    opened_at: Mapped[datetime] = mapped_column(Moment)
    closed_at: Mapped[datetime | None] = mapped_column(Moment)


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_async_engine(url, pool_pre_ping=True, pool_recycle=3600)
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[AsyncSession]:
        """A transaction: saved at the end of the block, undone if it raises."""
        async with self._sessions() as session, session.begin():
            yield session

    async def close(self) -> None:
        await self.engine.dispose()
