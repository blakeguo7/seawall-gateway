"""Passwords, tokens, and the encryption of users' API keys."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import secrets
from typing import Mapping

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    """What is stored of a token. It is long and random, so a plain hash is enough (a password's is not)."""
    return hashlib.sha256(token.encode()).hexdigest()


class Passwords:
    """Argon2, which is slow and needs memory on purpose: that is what makes guessing expensive."""

    def __init__(self) -> None:
        self._hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
        self._nobody = self._hasher.hash(new_token())
        self._at_once = asyncio.Semaphore(4)

    async def hash(self, password: str) -> str:
        async with self._at_once:
            return await asyncio.to_thread(self._hasher.hash, password)

    async def matches(self, password: str, stored: str | None) -> bool:
        """``stored`` is None for a user who does not exist: that takes as long, so nobody can tell."""

        def check() -> bool:
            try:
                return self._hasher.verify(stored or self._nobody, password) and stored is not None
            except (VerificationError, InvalidHashError):
                return False

        async with self._at_once:
            return await asyncio.to_thread(check)


class SealError(Exception):
    """A stored secret cannot be opened: it was changed, moved, or its master key is gone."""


class Vault:
    """Encrypts what must be readable again, with AES-256-GCM.

    Each secret is bound to its owner and purpose: a row copied to another user cannot be opened. A
    sealed secret is ``version (1 byte) | nonce (12) | ciphertext and tag``; the version says which
    master key it needs, so the key can be changed without losing old secrets.
    """

    def __init__(self, master_keys: Mapping[int, bytes]) -> None:
        if not master_keys:
            raise ValueError("no master key")
        self._keys = {version: self._derive(key, "seal") for version, key in master_keys.items()}
        self._current = next(iter(master_keys))
        self._room_key = self._derive(master_keys[self._current], "room")

    @staticmethod
    def _derive(key: bytes, purpose: str) -> bytes:
        """A key of its own for every purpose."""
        return hmac.digest(key, f"seawall-gateway/{purpose}".encode(), "sha256")

    def seal(self, secret: str, *, bound_to: str) -> bytes:
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._keys[self._current]).encrypt(nonce, secret.encode(), bound_to.encode())
        return bytes([self._current]) + nonce + ciphertext

    def open(self, sealed: bytes, *, bound_to: str) -> str:
        try:
            key = self._keys[sealed[0]]
            return AESGCM(key).decrypt(sealed[1:13], sealed[13:], bound_to.encode()).decode()
        except (KeyError, IndexError, ValueError, InvalidTag) as exc:
            raise SealError("the secret cannot be opened") from exc

    def room_token(self, user_id: int) -> str:
        """The token a user's Seawall asks for. Worked out, not stored; only the gateway uses it."""
        return hmac.new(self._room_key, str(user_id).encode(), "sha256").hexdigest()
