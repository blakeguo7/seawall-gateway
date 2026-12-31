"""Settings, read from environment variables that begin with ``GATEWAY_``."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Provider(BaseModel):
    """A company whose models users can use with a key of their own."""

    name: str
    base_url: str
    api: Literal["openai-compatible", "openai-responses", "claude-api"] = "openai-compatible"  # Seawall's profile for it
    example_model: str
    models_url: str | None = None  # where a key is tried out; ``base_url`` + ``/models`` if not given
    headers: dict[str, str] = {}  # sent along when a key is tried out
    usable_models: str = ""  # how the names of the models an agent can use begin, where the list has others too
    key_url: str = ""  # the provider's page where users get a key

    @property
    def check_url(self) -> str:
        return self.models_url or f"{self.base_url}/models"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GATEWAY_")

    database_url: str  # mysql+asyncmy://user:password@host/database
    # The keys that everything secret is protected with: "1:<base64 of 32 bytes>", and after a change
    # "2:<new>,1:<old>". The first one is used for new secrets, the others only to read old ones.
    master_keys: Annotated[dict[int, bytes], NoDecode]
    keeper_url: str = "http://keeper:9000"
    keeper_token: str
    providers_file: Path = Path(__file__).with_name("providers.json")

    web_dir: Path = Path("web/dist")  # the built web page; without it there is only the API

    max_open_rooms: int = 5  # users whose containers run at the same time
    idle_minutes: float = 15  # a room nobody uses is closed after this
    evict_minutes: float = 5  # when all rooms are taken, one unused for this long makes place

    notice_file: Path = Path("notice.md")  # what people agree to when they register; may be missing
    status_file: Path | None = None  # where ops/watch.py writes how the server is

    login_days: int = 30
    cookie_secure: bool = True  # False only to try it over plain http
    docs: bool = False  # FastAPI's own pages about the API, at /docs

    requests_per_minute: int = 240  # by one user
    messages_per_minute: int = 10  # by one user
    streams_per_user: int = 5  # event streams open at once
    attempts_per_minute: int = 10  # to log in or register, from one address
    max_upload_bytes: int = 60 * 1024 * 1024

    @field_validator("master_keys", mode="before")
    @classmethod
    def _read_keys(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        keys: dict[int, bytes] = {}
        for part in value.split(","):
            version, _, encoded = part.strip().partition(":")
            key = base64.b64decode(encoded, validate=True)
            if len(key) != 32 or not 0 < int(version) < 256:
                raise ValueError("a master key is '<number from 1 to 255>:<base64 of 32 bytes>'")
            keys[int(version)] = key
        return keys

    def providers(self) -> dict[str, Provider]:
        listed = json.loads(self.providers_file.read_text())
        return {name: Provider(**fields) for name, fields in listed.items()}
