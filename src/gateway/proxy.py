"""Passes a user's requests on to their own Seawall, and its answers back.

The paths and answers are Seawall's own (its docs/server.md). Which room a request goes to depends on
who is logged in and on nothing in the request, so there is no way to name somebody else's.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from gateway.auth import Me
from gateway.errors import Problem
from gateway.rooms import Visit
from gateway.services import Services, services

log = logging.getLogger(__name__)
router = APIRouter(tags=["seawall"])

SESSION = r"sessions/[0-9a-f]{12}"
OPEN_TO_USERS = [  # everything else (/v1/status) is the gateway's business
    (method, re.compile(path)) for method, path in (
        ("GET", "sessions"), ("POST", "sessions"), ("GET", SESSION), ("PATCH", SESSION), ("DELETE", SESSION),
        ("GET", f"{SESSION}/messages"), ("POST", f"{SESSION}/messages"), ("POST", f"{SESSION}/interrupt"),
        ("GET", f"{SESSION}/events"), ("GET", f"{SESSION}/runs"), ("GET", f"{SESSION}/audit"),
        ("GET", f"{SESSION}/approvals"), ("POST", f"{SESSION}/approvals/[0-9a-f]{{1,32}}"),
        ("GET", "files"), ("GET", "files/content"), ("PUT", "files/content"),
    )
]
# Tools that cannot work inside a room: there is no scheduler, and no key for pictures. Without them the
# model does not waste a step on trying. Searching the web needs a network that is open.
USELESS_TOOLS = [
    "image_generation", "image_to_text", "cron_create", "cron_delete", "cron_list", "cron_toggle",
    "remote_trigger", "mcp_auth", "config",
]
TO_SEAWALL = ("accept", "content-type", "content-length", "last-event-id", "range")
TO_USER = (
    "content-type", "content-length", "content-disposition", "content-range", "accept-ranges", "location",
    "retry-after", "cache-control", "x-content-type-options", "x-accel-buffering",
)
MAX_SPEC_BYTES = 64 * 1024


class Relay(StreamingResponse):
    """An answer passed on as it arrives. However it ends, the connection and the visit end with it."""

    def __init__(self, upstream: httpx.Response, visit: Visit) -> None:
        headers = {name: value for name, value in upstream.headers.items() if name in TO_USER}
        super().__init__(self._pass_on(upstream), upstream.status_code, headers)
        self._upstream, self._visit = upstream, visit

    @staticmethod
    async def _pass_on(upstream: httpx.Response) -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        except httpx.HTTPError as exc:  # the room closed or broke: the user's connection closes too
            log.info("an answer was cut off: %s", type(exc).__name__)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._visit.leave()
            await self._upstream.aclose()


async def _new_session(request: Request, *, can_search: bool) -> bytes:
    """The body of ``POST /v1/sessions``, with the tools that cannot work taken out."""
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_SPEC_BYTES:
            raise Problem(413, "body_too_large", f"request bodies are limited to {MAX_SPEC_BYTES} bytes")
    try:
        spec: Any = json.loads(raw) if raw.strip() else {}
    except ValueError as exc:
        raise Problem(400, "invalid_json", "the body is not valid JSON") from exc
    if not isinstance(spec, dict) or not isinstance(spec.get("disallowed_tools", []), list):
        raise Problem(422, "invalid_request", "the body must be an object, and disallowed_tools a list")
    spec["disallowed_tools"] = [
        *spec.get("disallowed_tools", []), *USELESS_TOOLS, *([] if can_search else ["web_search"]),
    ]
    return json.dumps(spec).encode()


@router.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def pass_on(path: str, request: Request, me: Me, s: Services = Depends(services)) -> Response:
    if not any(request.method == method and allowed.fullmatch(path) for method, allowed in OPEN_TO_USERS):
        raise Problem(404, "not_found", "there is nothing here")
    is_message = request.method == "POST" and path.endswith("/messages")
    if is_message:
        s.messages.take(me.id)
    declared = request.headers.get("content-length", "0")
    if not declared.isdigit() or int(declared) > s.settings.max_upload_bytes:
        raise Problem(413, "body_too_large", f"requests are limited to {s.settings.max_upload_bytes} bytes")
    watching = path.endswith("/events") or (is_message and "text/event-stream" in request.headers.get("accept", ""))
    has_body = request.method in ("POST", "PUT", "PATCH")
    headers = {
        name: request.headers[name] for name in TO_SEAWALL
        if name in request.headers and (has_body or not name.startswith("content-"))
    }
    headers["accept-encoding"] = "identity"
    content: bytes | AsyncIterator[bytes] | None = None
    if request.method == "POST" and path == "sessions":
        content = await _new_session(request, can_search=me.network == "open")
        headers["content-length"], headers["content-type"] = str(len(content)), "application/json"
    elif has_body:
        content = request.stream()

    visit = await s.rooms.enter(me.id, watching=watching)
    try:
        headers["authorization"] = f"Bearer {visit.token}"
        upstream = await s.http.send(
            s.http.build_request(
                request.method, f"{visit.address}/v1/{path}", params=request.query_params.multi_items(),
                headers=headers, content=content, timeout=httpx.Timeout(10, read=None),
            ),
            stream=True,
        )
    except BaseException as exc:
        visit.leave()
        if isinstance(exc, ClientDisconnect):
            raise Problem(400, "cut_off", "the connection closed before the whole request arrived") from exc
        if isinstance(exc, httpx.HTTPError):
            visit.mark_broken()
            log.warning("the room of user %d does not answer: %s", me.id, type(exc).__name__)
            raise Problem(502, "room_unavailable", "your room does not answer; try again", retry_after=2) from exc
        raise
    return Relay(upstream, visit)
