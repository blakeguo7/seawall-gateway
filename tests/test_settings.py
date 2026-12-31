"""The user's API key and the sites they add; and how secrets are kept."""

from __future__ import annotations

import re

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from gateway.config import Settings
from gateway.db import ModelKey
from gateway.security import SealError, Vault
from tests.conftest import GOOD_KEY, code

KEY = {"provider": "test", "model": "m-1", "key": GOOD_KEY}


async def test_a_key_is_tried_out_stored_encrypted_and_never_shown_again(gateway):
    alice = await gateway.user("alice", key=False)
    assert (await alice.get("/api/key")).json() == {"key": None}
    assert code(await alice.put("/api/key", json={**KEY, "key": "sk-wrong-key"})) == (422, "key_refused")
    assert code(await alice.put("/api/key", json={**KEY, "provider": "down"})) == (502, "provider_unreachable")
    assert (await alice.get("/api/key")).json() == {"key": None}  # neither was stored

    saved = await alice.put("/api/key", json=KEY)
    assert saved.json()["key"]["last4"] == "WXYZ" and GOOD_KEY not in saved.text
    assert GOOD_KEY not in (await alice.get("/api/key")).text
    async with gateway.db.begin() as db:
        assert GOOD_KEY.encode() not in (await db.scalar(select(ModelKey))).sealed_key

    assert (await alice.delete("/api/key")).status_code == 204
    assert (await alice.get("/api/key")).json() == {"key": None}


@pytest.mark.parametrize("change,expected", [
    ({"provider": "nope"}, "unknown_provider"), ({"key": "with space inside"}, "bad_key"), ({"key": "sk-line\nbreak"}, "bad_key"),
    ({"key": "short"}, "bad_key"), ({"model": "m 1"}, "invalid_request"), ({"model": "-x"}, "invalid_request"), ({"key": "schlüssel-123"}, "bad_key"),
])
async def test_what_could_not_be_a_key_or_model_is_refused_and_not_repeated(gateway, change, expected):
    alice = await gateway.user("alice", key=False)
    answer = await alice.put("/api/key", json={**KEY, **change})
    assert code(answer) == (422, expected) and GOOD_KEY not in answer.text


async def test_the_model_can_be_changed_without_the_key(gateway):
    alice = await gateway.user("alice")
    assert (await alice.put("/api/key", json={"provider": "test", "model": "m-2"})).json()["key"]["model"] == "m-2"
    assert code(await alice.put("/api/key", json={"provider": "other", "model": "m-2"})) == (422, "key_needed")
    await alice.get("/v1/sessions")
    spec = next(iter(gateway.keeper.specs.values()))
    assert (spec["model_name"], spec["model_api_key"]) == ("m-2", GOOD_KEY)


async def test_the_models_of_a_key_can_be_listed_before_and_after_it_is_saved(gateway):
    alice = await gateway.user("alice", key=False)
    assert (await alice.post("/api/models", json={"provider": "test", "key": GOOD_KEY})).json() == {"models": ["m-1", "m-2"]}
    assert code(await alice.post("/api/models", json={"provider": "test", "key": "sk-wrong-key"})) == (422, "key_refused")
    assert code(await alice.post("/api/models", json={"provider": "test"})) == (422, "key_needed")
    await alice.put("/api/key", json=KEY)
    assert (await alice.post("/api/models", json={"provider": "test"})).json() == {"models": ["m-1", "m-2"]}
    assert code(await alice.post("/api/models", json={"provider": "other"})) == (422, "key_needed")


async def test_a_provider_with_its_own_interface_and_a_long_list_of_models(gateway):
    """As OpenAI and Claude: a header of their own, models an agent cannot use, and another profile in the room."""
    alice = await gateway.user("alice", key=False)
    models = (await alice.post("/api/models", json={"provider": "picky", "key": GOOD_KEY})).json()["models"]
    assert models == ["gpt-10-x", "gpt-6.2-sol", "o3"]
    assert (await alice.put("/api/key", json={**KEY, "provider": "picky"})).status_code == 200
    await alice.get("/v1/sessions")
    assert next(iter(gateway.keeper.specs.values()))["model_api"] == "openai-responses"


async def test_a_provider_that_does_not_serve_this_region_does_not_blame_the_key(gateway):
    alice = await gateway.user("alice", key=False)
    assert code(await alice.put("/api/key", json={**KEY, "provider": "elsewhere"})) == (502, "region_refused")


def test_the_providers_that_ship_are_complete():
    listed = Settings(database_url="x", master_keys={1: b"k" * 32}, keeper_token="t").providers()
    assert list(listed) == ["deepseek", "qwen", "glm", "claude", "openai"]
    assert {name: p.api for name, p in listed.items() if p.api != "openai-compatible"} == {"claude": "claude-api", "openai": "openai-responses"}
    for provider in listed.values():
        assert provider.base_url.startswith("https://") and provider.key_url.startswith("https://")
        assert re.match(provider.usable_models, provider.example_model)


async def test_a_key_moved_to_another_users_row_cannot_be_used(gateway):
    """Someone who can write to the database must not be able to spend another user's key."""
    await gateway.user("alice")
    mallory = await gateway.user("mallory")
    async with gateway.db.begin() as db:
        await db.execute(text(
            "UPDATE model_keys m, model_keys a, users u SET m.sealed_key = a.sealed_key "
            "WHERE u.username = 'alice' AND a.user_id = u.id AND m.user_id <> u.id"
        ))
    assert code(await mallory.get("/v1/sessions")) == (409, "no_key")
    assert gateway.keeper.specs == {}


async def test_the_web_is_open_until_the_user_makes_a_list(gateway):
    alice = await gateway.user("alice")
    assert (await alice.get("/api/network")).json() == {"mode": "open", "hosts": []}
    await alice.get("/v1/sessions")
    spec = next(iter(gateway.keeper.specs.values()))
    assert (spec["network"], spec["sites"]) == ("open", [])

    saved = await alice.put("/api/network", json={"mode": "list", "hosts": ["GitHub.com ", "docs.python.org", "github.com."]})
    assert saved.json() == {"mode": "list", "hosts": ["docs.python.org", "github.com"]} == (await alice.get("/api/network")).json()
    await alice.get("/v1/sessions")
    spec = next(iter(gateway.keeper.specs.values()))
    assert (spec["network"], spec["sites"]) == ("list", ["docs.python.org", "github.com"])

    # switching back and forth does not lose the list
    assert (await alice.put("/api/network", json={"mode": "open"})).json() == {"mode": "open", "hosts": ["docs.python.org", "github.com"]}
    await alice.get("/v1/sessions")
    assert next(iter(gateway.keeper.specs.values()))["sites"] == []


async def test_listed_sites_are_whole_public_names(gateway):
    alice = await gateway.user("alice", key=False)
    await alice.put("/api/network", json={"mode": "list", "hosts": ["github.com"]})
    for bad in ("localhost", "10.0.0.1", "169.254.169.254", ".com", "*.github.com", ".github.com", "github", "a b.com", "x.local",
                "mysql", "metadata.google.internal", "https://github.com", "github.com/x", "github.com:22", "a,b.com", "[::1]", ""):
        assert code(await alice.put("/api/network", json={"mode": "list", "hosts": [bad]})) == (422, "bad_host"), bad
    for wrong in ({"mode": "list", "hosts": [f"a{n}.com" for n in range(21)]}, {"mode": "all"}, {"hosts": []}):
        assert code(await alice.put("/api/network", json=wrong)) == (422, "invalid_request")
    assert (await alice.get("/api/network")).json() == {"mode": "list", "hosts": ["github.com"]}


# --- the vault ----------------------------------------------------------------------------------


def test_a_secret_opens_only_for_what_it_is_bound_to():
    vault = Vault({1: b"a" * 32})
    sealed = vault.seal("secret", bound_to="model-key:1:test")
    assert vault.open(sealed, bound_to="model-key:1:test") == "secret"
    assert sealed != vault.seal("secret", bound_to="model-key:1:test")  # equal secrets do not look equal
    for broken in (sealed[:-1] + b"\0", b"\x02" + sealed[1:], b"", sealed[:5]):
        with pytest.raises(SealError):
            vault.open(broken, bound_to="model-key:1:test")
    with pytest.raises(SealError):
        vault.open(sealed, bound_to="model-key:2:test")


def test_the_master_key_can_be_changed_without_losing_old_secrets():
    old = Vault({1: b"a" * 32})
    sealed = old.seal("secret", bound_to="x")
    both = Vault({2: b"b" * 32, 1: b"a" * 32})
    assert both.open(sealed, bound_to="x") == "secret"
    assert both.seal("new", bound_to="x")[0] == 2
    with pytest.raises(SealError):
        Vault({2: b"b" * 32}).open(sealed, bound_to="x")


def test_room_tokens_differ_by_user_and_master_key():
    one, other = Vault({1: b"a" * 32}), Vault({1: b"b" * 32})
    assert len({one.room_token(1), one.room_token(2), other.room_token(1)}) == 3


def test_bad_master_keys_stop_the_gateway_from_starting():
    fields = {"database_url": "x", "keeper_token": "y"}
    assert Settings(**fields, master_keys="2:" + "QUFB" * 10 + "QUE=,1:" + "QkJC" * 10 + "QkI=").master_keys.keys() == {2, 1}
    for bad in ("", "1:short", "0:" + "QUFB" * 10 + "QUE=", "QUFB"):
        with pytest.raises((ValidationError, ValueError)):
            Vault(Settings(**fields, master_keys=bad).master_keys)
