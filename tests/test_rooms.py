"""Requests reach the right room; rooms open, close, and share the places there are."""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select

from gateway.db import RoomRecord, User
from gateway.errors import Problem
from gateway.limits import RateLimit
from tests.conftest import code

SESSION = "/v1/sessions/0123456789ab"


async def id_of(gateway, name: str) -> int:
    async with gateway.db.begin() as db:
        return await db.scalar(select(User.id).where(User.username == name))


# --- who gets where -----------------------------------------------------------------------------


async def test_everyone_reaches_their_own_room_and_no_other(gateway):
    alice, bob = await gateway.user("alice"), await gateway.user("bob")
    a, b = await id_of(gateway, "alice"), await id_of(gateway, "bob")
    answers = await asyncio.gather(*(who.get(SESSION) for who in (alice, bob) * 5))
    assert [r.json()["room_of"] for r in answers] == [a, b] * 5
    tokens = {gateway.keeper.specs[a]["server_token"], gateway.keeper.specs[b]["server_token"]}
    assert len(tokens) == 2

    # nothing a client sends decides which room it is
    sly = {"X-User": str(b), "X-Forwarded-User": "bob", "Cookie": "user=bob", "Host": "bob"}
    assert (await alice.get(SESSION, headers=sly, params={"user_id": b})).json()["room_of"] == a


async def test_only_what_is_needed_is_passed_on(gateway):
    alice = await gateway.user("alice")
    answer = await alice.put("/v1/files/content", params={"path": "a b/ü.txt", "overwrite": "1"}, content=b"\x00\xffdata",
                             headers={"X-Evil": "1", "Cookie": "seawall_login=x"})
    assert answer.json()["got"] == "\x00\xffdata"
    assert answer.headers["content-disposition"] == "attachment" and "x-internal" not in answer.headers
    room = next(iter(gateway.keeper.rooms.values()))
    seen = room.seen[-1]
    assert (seen["method"], seen["path"]) == ("PUT", "/v1/files/content") and "overwrite=1" in seen["query"]
    assert seen["headers"]["authorization"] == f"Bearer {room.token}"  # the room's token, not the user's
    assert "cookie" not in seen["headers"] and "x-evil" not in seen["headers"]


@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/status"), ("GET", "/v1/"), ("GET", "/v1/sessions/../status"), ("GET", "/v1/sessions/%2e%2e/status"),
    ("GET", "/v1/sessions/0123456789AB"), ("GET", "/v1/sessions/0123456789ab/"), ("PUT", "/v1/sessions"), ("GET", "/healthz/x"),
])
async def test_what_is_not_on_the_list_is_not_passed_on(gateway, method, path):
    alice = await gateway.user("alice")
    assert (await alice.request(method, path)).status_code == 404
    assert gateway.keeper.log == []


async def test_new_sessions_come_without_the_tools_that_cannot_work(gateway):
    alice = await gateway.user("alice")
    await alice.post("/v1/sessions", json={"title": "x", "disallowed_tools": ["bash"], "permission_mode": "full_auto"})
    first = json.loads(next(iter(gateway.keeper.rooms.values())).seen[-1]["body"])
    assert (first["title"], first["permission_mode"], first["disallowed_tools"][0]) == ("x", "full_auto", "bash")
    assert "cron_create" in first["disallowed_tools"] and "web_search" not in first["disallowed_tools"]
    await alice.put("/api/network", json={"mode": "list"})
    await alice.post("/v1/sessions")
    assert "web_search" in json.loads(next(iter(gateway.keeper.rooms.values())).seen[-1]["body"])["disallowed_tools"]


async def test_a_session_can_be_changed_but_only_a_session(gateway):
    alice = await gateway.user("alice")
    answer = await alice.patch(SESSION, json={"permission_mode": "full_auto"})
    assert json.loads(answer.json()["got"]) == {"permission_mode": "full_auto"}
    assert (await alice.patch("/v1/sessions", json={})).status_code == 404
    assert (await alice.patch("/v1/files/content?path=x", json={})).status_code == 404


async def test_bad_session_requests_do_not_get_through(gateway):
    alice = await gateway.user("alice")
    assert code(await alice.post("/v1/sessions", content=b"[1]")) == (422, "invalid_request")
    assert code(await alice.post("/v1/sessions", content=b"{")) == (400, "invalid_json")
    assert code(await alice.post("/v1/sessions", content=b" " * 70_000)) == (413, "body_too_large")


async def test_a_request_that_is_too_large_is_refused_before_it_is_read(make_gateway):
    gateway = await make_gateway(max_upload_bytes=1000)
    alice = await gateway.user("alice")
    assert code(await alice.put("/v1/files/content?path=x", content=b"x" * 1001)) == (413, "body_too_large")
    assert gateway.keeper.log == []


# --- streams ------------------------------------------------------------------------------------


async def test_events_arrive_one_by_one_and_leaving_ends_the_stream_inside_too(gateway):
    alice = await gateway.user("alice")
    async with alice.stream("GET", f"{SESSION}/events", headers={"Last-Event-ID": "7"}) as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        chunks = stream.aiter_raw()
        assert b"first" in await asyncio.wait_for(anext(chunks), 5)  # and the last one is still to come
        room = next(iter(gateway.keeper.rooms.values()))
        assert room.seen[-1]["headers"]["last-event-id"] == "7"
    await asyncio.wait_for(room.stream_closed.wait(), 5)
    for _ in range(100):
        if next(iter(gateway.rooms._rooms.values())).watchers == 0:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the visit did not end with the stream")


async def test_a_user_cannot_hold_any_number_of_streams(make_gateway):
    gateway = await make_gateway(streams_per_user=1)
    alice = await gateway.user("alice")
    async with alice.stream("GET", f"{SESSION}/events") as stream:
        chunks = stream.aiter_raw()  # kept: without it the connection would close right away
        await anext(chunks)
        assert code(await alice.get(f"{SESSION}/events")) == (429, "too_many_streams")
        assert (await alice.get(SESSION)).status_code == 200


# --- opening ------------------------------------------------------------------------------------


async def test_a_room_opens_once_however_many_requests_arrive_together(gateway):
    alice = await gateway.user("alice")
    gateway.keeper.delay = 0.2
    assert {r.status_code for r in await asyncio.gather(*(alice.get(SESSION) for _ in range(10)))} == {200}
    assert [what for what, _ in gateway.keeper.log] == ["open"]


async def test_the_room_is_made_from_the_users_own_settings(gateway):
    alice = await gateway.user("alice")
    await alice.put("/api/network", json={"mode": "list", "hosts": ["github.com"]})
    await alice.get(SESSION)
    spec = next(iter(gateway.keeper.specs.values()))
    assert spec["sites"] == ["github.com"] and spec["model_name"] == "m-1" and spec["model_base_url"].endswith("/v1")
    assert len(spec["server_token"]) == 64


async def test_without_a_key_there_is_no_room(gateway):
    alice = await gateway.user("alice", key=False)
    assert code(await alice.get(SESSION)) == (409, "no_key")
    assert gateway.keeper.log == [] and gateway.rooms.open_rooms() == 0


async def test_a_room_that_does_not_open_gives_its_place_back(gateway):
    alice = await gateway.user("alice")
    gateway.keeper.broken = True
    assert code(await alice.get(SESSION)) == (503, "room_failed")
    assert gateway.rooms.open_rooms() == 0
    gateway.keeper.broken = False
    assert (await alice.get(SESSION)).status_code == 200


async def test_a_room_that_died_is_opened_again(gateway):
    alice = await gateway.user("alice")
    await alice.get(SESSION)
    await gateway.keeper._stop(await id_of(gateway, "alice"))
    assert code(await alice.get(SESSION)) == (502, "room_unavailable")
    assert (await alice.get(SESSION)).status_code == 200


async def test_a_restarted_gateway_finds_the_open_rooms(make_gateway):
    first = await make_gateway()
    alice = await first.user("alice")
    await alice.get(SESSION)
    second = await make_gateway(keeper=first.keeper)
    again = second.client(alice.headers["authorization"].split()[1])
    assert (await again.get(SESSION)).status_code == 200
    assert [what for what, _ in first.keeper.log] == ["open"] and second.rooms.open_rooms() == 1


# --- closing ------------------------------------------------------------------------------------


def look_unused(gateway, seconds: float) -> None:
    for room in gateway.rooms._rooms.values():
        room.last_used -= seconds


async def test_an_unused_room_closes_and_opens_again_when_it_is_needed(gateway):
    alice = await gateway.user("alice")
    await alice.get(SESSION)
    await gateway.rooms.sweep()
    look_unused(gateway, 14 * 60)
    await gateway.rooms.sweep()
    assert gateway.rooms.open_rooms() == 1  # not yet
    look_unused(gateway, 2 * 60)
    await gateway.rooms.sweep()
    assert gateway.rooms.open_rooms() == 0 and gateway.keeper.log[-1][0] == "close"
    async with gateway.db.begin() as db:
        assert (await db.scalar(select(RoomRecord))).closed_at is not None
    assert (await alice.get(SESSION)).status_code == 200


async def test_a_room_with_a_running_task_or_someone_watching_stays_open(gateway):
    alice = await gateway.user("alice")
    await alice.get(SESSION)
    room = next(iter(gateway.keeper.rooms.values()))
    room.running = 1
    look_unused(gateway, 3600)
    await gateway.rooms.sweep()
    assert gateway.rooms.open_rooms() == 1
    room.running = 0
    await gateway.rooms.sweep()
    assert gateway.rooms.open_rooms() == 1  # the wait begins when the task has ended

    async with alice.stream("GET", f"{SESSION}/events") as stream:
        chunks = stream.aiter_raw()  # kept: without it the connection would close right away
        await anext(chunks)
        look_unused(gateway, 3600)
        await gateway.rooms.sweep()
        assert gateway.rooms.open_rooms() == 1


async def test_new_settings_close_the_room_but_never_under_a_running_task(gateway):
    alice = await gateway.user("alice")
    await alice.get(SESSION)
    room = next(iter(gateway.keeper.rooms.values()))
    room.running = 1
    change = {"mode": "list", "hosts": ["github.com"]}
    assert code(await alice.put("/api/network", json=change)) == (409, "busy")
    assert (await alice.get("/api/network")).json() == {"mode": "open", "hosts": []}
    room.running = 0
    assert (await alice.put("/api/network", json=change)).status_code == 200
    assert gateway.rooms.open_rooms() == 0
    await alice.get(SESSION)
    assert next(iter(gateway.keeper.specs.values()))["sites"] == ["github.com"]


# --- when all places are taken ------------------------------------------------------------------


async def test_when_all_places_are_taken_the_longest_unused_room_makes_way(make_gateway):
    gateway = await make_gateway(max_open_rooms=2)
    alice, bob, carol = [await gateway.user(name) for name in ("alice", "bob", "carol")]
    a, b, c = [await id_of(gateway, name) for name in ("alice", "bob", "carol")]
    await alice.get(SESSION)
    await bob.get(SESSION)
    refused = await carol.get(SESSION)
    assert code(refused) == (503, "all_rooms_taken") and refused.headers["retry-after"] == "60"

    gateway.rooms._rooms[a].last_used -= 10 * 60
    gateway.rooms._rooms[b].last_used -= 20 * 60
    gateway.keeper.rooms[b].running = 1  # longest unused, but at work
    assert (await carol.get(SESSION)).status_code == 200
    assert set(gateway.keeper.rooms) == {b, c}


async def test_a_crowd_does_not_get_more_places_than_there_are(make_gateway):
    gateway = await make_gateway(max_open_rooms=2)
    users = [await gateway.user(f"user{n}") for n in range(6)]
    gateway.keeper.delay = 0.1
    answers = await asyncio.gather(*(user.get(SESSION) for user in users))
    assert sorted(a.status_code for a in answers) == [200, 200, 503, 503, 503, 503]
    assert len(gateway.keeper.rooms) == 2


# --- how often ----------------------------------------------------------------------------------


async def test_messages_are_limited_for_each_user_on_their_own(make_gateway):
    gateway = await make_gateway(messages_per_minute=2)
    alice, bob = await gateway.user("alice"), await gateway.user("bob")
    answers = [await alice.post(f"{SESSION}/messages", json={"text": "hi"}) for _ in range(3)]
    assert [a.status_code for a in answers] == [200, 200, 429] and answers[-1].headers["retry-after"] == "30"
    assert (await bob.post(f"{SESSION}/messages", json={"text": "hi"})).status_code == 200
    assert (await alice.get(SESSION)).status_code == 200


def test_the_bucket_fills_up_again_at_a_steady_pace():
    time = [0.0]
    limit = RateLimit(6, clock=lambda: time[0])
    for _ in range(6):
        limit.take("a")
    with pytest.raises(Problem) as refused:
        limit.take("a")
    assert refused.value.retry_after == 10
    limit.take("b")
    time[0] += 10
    limit.take("a")
    with pytest.raises(Problem):
        limit.take("a")
    time[0] += 3600  # and never holds more than its size
    for _ in range(6):
        limit.take("a")
    with pytest.raises(Problem):
        limit.take("a")
