"""What the handlers need, put together once when the gateway starts."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from fastapi import Request

from gateway.config import Provider, Settings
from gateway.db import Database
from gateway.limits import RateLimit
from gateway.rooms import Rooms
from gateway.security import Passwords, Vault


@dataclass
class Services:
    settings: Settings
    db: Database
    vault: Vault
    passwords: Passwords
    providers: dict[str, Provider]
    http: httpx.AsyncClient  # to the providers and to users' Seawalls
    rooms: Rooms
    requests: RateLimit
    messages: RateLimit
    attempts: RateLimit


def services(request: Request) -> Services:
    found: Services = request.app.state.services
    return found
