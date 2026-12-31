"""The keeper's interface, without Docker. scripts/test_service_e2e.py tries it on real containers."""

from __future__ import annotations

import httpx
import pytest

from keeper.app import Settings, create_app
from keeper.rooms import RoomKeeper, RoomLimits, RoomSpec

TOKEN = "t" * 20
SPEC = {
    "server_token": "s" * 64, "model_api": "openai-compatible", "model_base_url": "https://api.deepseek.com/v1", "model_name": "deepseek-chat",
    "model_api_key": "sk-123456", "network": "list", "sites": ["github.com"],
}


class Recorder:
    """Stands in for RoomKeeper."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def open(self, user_id: int, spec: RoomSpec) -> str:
        self.calls.append(("open", user_id, spec))
        if user_id == 13:
            raise RuntimeError("the reason, with a secret in it")
        return "http://address"

    def close(self, user_id: int) -> None:
        self.calls.append(("close", user_id))

    def delete(self, user_id: int) -> None:
        self.calls.append(("delete", user_id))

    def list(self) -> dict[int, str]:
        return {7: "http://address"}


@pytest.fixture
async def keeper():
    recorder = Recorder()
    app = create_app(Settings(token=TOKEN), recorder)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://keeper") as http:
        http.recorder = recorder
        http.headers["Authorization"] = f"Bearer {TOKEN}"
        yield http


async def test_it_does_what_the_gateway_asks(keeper):
    assert (await keeper.post("/rooms/7/open", json=SPEC)).json() == {"address": "http://address"}
    assert (await keeper.get("/rooms")).json() == {"rooms": [{"user_id": 7, "address": "http://address"}]}
    assert (await keeper.post("/rooms/7/close")).status_code == 204
    assert (await keeper.delete("/rooms/7")).status_code == 204
    assert keeper.recorder.calls == [("open", 7, RoomSpec(**SPEC)), ("close", 7), ("delete", 7)]


async def test_nobody_else_is_listened_to(keeper):
    for method, path in (("GET", "/rooms"), ("POST", "/rooms/7/open"), ("POST", "/rooms/7/close"), ("DELETE", "/rooms/7")):
        for header in ("", "Bearer ", "Bearer wrong", TOKEN):
            assert (await keeper.request(method, path, json=SPEC, headers={"Authorization": header})).status_code == 401
    assert keeper.recorder.calls == []


@pytest.mark.parametrize("change", [
    {"image": "evil"}, {"command": "sh"}, {"volumes": ["/:/host"]}, {"model_api_key": "a b"}, {"model_name": "x\ny"},
    {"model_base_url": "file:///etc/passwd"}, {"server_token": "short"}, {"sites": ["a.com,b.com"]}, {"sites": ["a.com"] * 21}, {"network": "host"},
])
async def test_there_is_no_way_to_ask_for_more_than_a_room(keeper, change):
    assert (await keeper.post("/rooms/7/open", json={**SPEC, **change})).status_code == 422
    assert keeper.recorder.calls == []


@pytest.mark.parametrize("user_id", ["0", "-1", "x", "7%2F8", "1.5"])
async def test_rooms_are_numbers(keeper, user_id):
    assert (await keeper.post(f"/rooms/{user_id}/open", json=SPEC)).status_code in (404, 422)
    assert keeper.recorder.calls == []


async def test_a_failure_does_not_tell_why(keeper):
    answer = await keeper.post("/rooms/13/open", json=SPEC)
    assert answer.status_code == 500 and "secret" not in answer.text


def test_every_user_has_a_network_of_their_own():
    keeper = RoomKeeper(RoomLimits(), client=object())
    assert keeper._addresses(1) == ("10.224.0.16/28", "10.224.0.18", "10.224.0.19")
    assert keeper._addresses(16) == ("10.224.1.0/28", "10.224.1.2", "10.224.1.3")
    assert keeper._addresses(keeper.last_user)[0] == "10.239.255.240/28"
    for wrong in (0, -1, keeper.last_user + 1):
        with pytest.raises(ValueError):
            keeper._addresses(wrong)
