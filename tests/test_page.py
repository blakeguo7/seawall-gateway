"""The web page: who may see it, and what it may load."""

from __future__ import annotations

import json
import time


async def test_the_page_is_served_and_may_load_nothing_from_elsewhere(make_gateway, tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<title>Seawall</title>")
    (web / "assets" / "index-abc.js").write_text("1")
    gateway = await make_gateway(web_dir=web)
    http = gateway.client()

    page = await http.get("/")
    assert page.status_code == 200 and "Seawall" in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy and "unsafe" not in policy
    assert page.headers["cache-control"] == "no-cache"  # so that a new version is seen at once
    assert "immutable" in (await http.get("/assets/index-abc.js")).headers["cache-control"]

    # the page does not get in the way of the API, nor lead out of its directory
    assert (await http.get("/api/me")).status_code == 401
    assert (await http.get("/v1/sessions")).status_code == 401
    for path in ("/api/nothing", "/../pyproject.toml", "/%2e%2e/providers.json"):
        answer = await http.get(path)
        assert answer.status_code == 404 and answer.json()["error"]["code"] == "not_found", path


async def test_without_a_page_there_is_only_the_api(gateway):
    assert (await gateway.client().get("/")).status_code == 404


async def test_the_notice_can_be_read_before_registering(make_gateway, tmp_path):
    (tmp_path / "notice.md").write_text("**Be kind**\n")
    assert (await (await make_gateway(notice_file=tmp_path / "notice.md")).client().get("/api/notice")).json() == {"text": "**Be kind**"}
    assert (await (await make_gateway(notice_file=tmp_path / "none")).client().get("/api/notice")).json() == {"text": ""}


async def test_the_status_says_what_is_wrong_and_notices_when_nobody_looks_any_more(make_gateway, tmp_path):
    file = tmp_path / "status.json"
    http = (await make_gateway(status_file=file)).client()

    async def status() -> tuple[int, list[str]]:
        answer = await http.get("/api/status")
        return answer.status_code, answer.json()["problems"]

    assert await status() == (503, ["watch"])  # nothing written yet
    file.write_text(json.dumps({"at": time.time(), "problems": []}))
    assert await status() == (200, [])
    file.write_text(json.dumps({"at": time.time(), "problems": ["backup", "disk"]}))
    assert await status() == (503, ["backup", "disk"])
    file.write_text(json.dumps({"at": time.time() - 3600, "problems": []}))
    assert await status() == (503, ["watch"])
    assert (await (await make_gateway()).client().get("/api/status")).status_code == 200  # on one's own machine
