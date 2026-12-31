"""Invites, passwords, logging in, and requests from other sites."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlalchemy import func, select, text

from gateway.db import Invite, Login, User
from tests.conftest import GOOD_KEY, PASSWORD, code


async def test_an_invite_lets_exactly_one_person_in(gateway):
    invite, http = await gateway.invite(), gateway.client()
    body = {"invite": invite, "username": "Alice", "password": PASSWORD}
    assert (await http.post("/api/register", json=body)).json() == {"username": "alice"}
    assert code(await http.post("/api/register", json={**body, "username": "bob"})) == (403, "bad_invite")
    assert code(await http.post("/api/register", json={**body, "invite": "wrong", "username": "bob"})) == (403, "bad_invite")
    late = await gateway.invite(days=-1)
    assert code(await http.post("/api/register", json={**body, "invite": late, "username": "bob"})) == (403, "bad_invite")


async def test_of_many_who_use_one_invite_at_the_same_moment_one_gets_in(gateway):
    invite, http = await gateway.invite(), gateway.client()
    answers = await asyncio.gather(*(
        http.post("/api/register", json={"invite": invite, "username": f"user{n}", "password": PASSWORD}) for n in range(8)
    ))
    assert sorted(a.status_code for a in answers) == [201] + [403] * 7
    async with gateway.db.begin() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 1


async def test_a_taken_name_does_not_use_up_the_invite(gateway):
    await gateway.user("alice", key=False)
    invite, http = await gateway.invite(), gateway.client()
    body = {"invite": invite, "username": "ALICE", "password": PASSWORD}
    assert code(await http.post("/api/register", json=body)) == (409, "username_taken")
    assert (await http.post("/api/register", json={**body, "username": "alice2"})).status_code == 201


@pytest.mark.parametrize("change", [
    {"username": "a"}, {"username": "a b"}, {"username": "../etc"}, {"username": "x" * 33}, {"password": "short"}, {"extra": 1},
])
async def test_bad_registrations_are_refused_without_repeating_what_was_sent(gateway, change):
    body = {"invite": await gateway.invite(), "username": "alice", "password": PASSWORD, **change}
    answer = await gateway.client().post("/api/register", json=body)
    assert code(answer) == (422, "invalid_request")
    assert "short" not in answer.text and PASSWORD not in answer.text


async def test_logging_in_and_out_with_a_cookie(gateway):
    await gateway.user("alice", key=False)
    browser = gateway.client()
    answer = await browser.post("/api/login", json={"username": " Alice ", "password": PASSWORD})
    assert answer.json() == {"username": "alice"}  # the token is not shown to scripts in the page
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert (await browser.get("/api/me")).json()["username"] == "alice"
    assert (await browser.post("/api/logout", headers={"Origin": gateway.url})).status_code == 204
    assert code(await browser.get("/api/me")) == (401, "not_logged_in")


async def test_the_cookie_is_for_https_only_unless_switched_off(make_gateway):
    gateway = await make_gateway(cookie_secure=True)
    await gateway.user("alice", key=False)
    answer = await gateway.client().post("/api/login", json={"username": "alice", "password": PASSWORD})
    assert "secure" in answer.headers["set-cookie"].lower()


async def test_wrong_name_and_wrong_password_look_the_same(gateway):
    await gateway.user("alice", key=False)
    http = gateway.client()
    wrong = [await http.post("/api/login", json={"username": u, "password": p}) for u, p in (("alice", "x" * 12), ("nobody", PASSWORD))]
    assert wrong[0].status_code == wrong[1].status_code == 401 and wrong[0].json() == wrong[1].json()


async def test_another_sites_page_cannot_act_for_a_logged_in_user(gateway):
    await gateway.user("alice", key=False)
    browser = gateway.client()
    await browser.post("/api/login", json={"username": "alice", "password": PASSWORD})
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}, {}):
        assert code(await browser.put("/api/network", json={"mode": "open"}, headers=headers)) == (403, "other_site")
    for headers in ({"Origin": gateway.url}, {"Sec-Fetch-Site": "same-origin"}):
        assert (await browser.put("/api/network", json={"mode": "open"}, headers=headers)).status_code == 200


async def test_changing_the_password_logs_out_everywhere_else(gateway):
    here = await gateway.user("alice", key=False)
    answer = await gateway.client().post("/api/login", json={"username": "alice", "password": PASSWORD, "token": True})
    there = gateway.client(answer.json()["token"])
    assert code(await here.post("/api/me/password", json={"old": "wrong", "new": "another password"})) == (403, "bad_credentials")
    assert (await here.post("/api/me/password", json={"old": PASSWORD, "new": "another password"})).status_code == 204
    assert (await here.get("/api/me")).status_code == 200
    assert (await there.get("/api/me")).status_code == 401
    assert (await there.post("/api/login", json={"username": "alice", "password": PASSWORD})).status_code == 401


async def test_a_blocked_user_is_out_at_once(gateway):
    alice = await gateway.user("alice", key=False)
    async with gateway.db.begin() as db:
        (await db.scalar(select(User))).blocked = True
    assert (await alice.get("/api/me")).status_code == 401
    assert (await alice.post("/api/login", json={"username": "alice", "password": PASSWORD})).status_code == 401


async def test_an_expired_login_is_no_login(gateway):
    alice = await gateway.user("alice", key=False)
    async with gateway.db.begin() as db:
        await db.execute(text("UPDATE logins SET expires_at = '2020-01-01'"))
    assert (await alice.get("/api/me")).status_code == 401


async def test_the_database_holds_nothing_that_logs_anyone_in(gateway):
    invite = await gateway.invite()
    alice = await gateway.user("alice")
    token = alice.headers["authorization"].split()[1]
    async with gateway.db.begin() as db:
        rows = [str([str(v) for v in row]) for table in ("users", "logins", "invites", "model_keys")
                for row in await db.execute(text(f"SELECT * FROM {table}"))]
        login = await db.scalar(select(Login))
        assert len(login.token_hash) == 64 and await db.scalar(select(func.count()).select_from(Invite)) == 2
    for secret in (token, invite, PASSWORD, GOOD_KEY):
        assert not any(secret in row for row in rows)


async def test_deleting_the_account_takes_everything_with_it(gateway):
    alice = await gateway.user("alice")
    await alice.put("/api/network", json={"mode": "list", "hosts": ["github.com"]})
    await alice.get("/v1/sessions")
    assert code(await alice.request("DELETE", "/api/me", json={"password": "wrong"})) == (403, "bad_credentials")

    gateway.keeper.broken = True  # nothing is lost half way: the user can try again
    assert code(await alice.request("DELETE", "/api/me", json={"password": PASSWORD})) == (503, "room_failed")
    assert (await alice.get("/api/me")).status_code == 200

    gateway.keeper.broken = False
    assert (await alice.request("DELETE", "/api/me", json={"password": PASSWORD})).status_code == 204
    assert gateway.keeper.log[-1][0] == "delete" and gateway.rooms.open_rooms() == 0
    async with gateway.db.begin() as db:
        for table in ("users", "logins", "model_keys", "sites", "rooms"):
            assert await db.scalar(text(f"SELECT COUNT(*) FROM {table}")) == 0, table


async def test_guessing_passwords_is_slowed_down(make_gateway):
    gateway = await make_gateway(attempts_per_minute=3)
    http = gateway.client()
    answers = [await http.post("/api/login", json={"username": "alice", "password": "x" * 12}) for _ in range(4)]
    assert [a.status_code for a in answers] == [401, 401, 401, 429]
    assert int(answers[-1].headers["retry-after"]) > 0


async def test_every_page_but_the_few_open_ones_needs_a_login(gateway):
    http = gateway.client("made-up-token")
    routes = [(method.upper(), path) for path, methods in gateway.app.openapi()["paths"].items() for method in methods]
    assert {("GET", "/v1/{path}"), ("DELETE", "/api/me"), ("PUT", "/api/key")} <= set(routes)
    for method, path in routes:
        if path in ("/api/register", "/api/login", "/api/notice"):
            continue
        answer = await http.request(method, path.replace("{path}", "sessions"), json={})
        assert answer.status_code == 401, (method, path, answer.status_code)
    assert (await http.get("/docs")).status_code == 404


async def test_answers_are_private(gateway):
    alice = await gateway.user("alice", key=False)
    answer: httpx.Response = await alice.get("/api/me")
    assert answer.headers["cache-control"] == "no-store" and answer.headers["x-content-type-options"] == "nosniff"
