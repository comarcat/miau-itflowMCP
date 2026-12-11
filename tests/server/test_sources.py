from __future__ import annotations

import ipaddress
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from miautrix_itflow_mcp.server import (
    _AllowedSourceMiddleware,
    create_http_app,
    create_server,
)


class _Downstream:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, _scope: Scope, _receive: Receive, send: Send) -> None:
        self.calls += 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def _settings(
    *,
    sources: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (),
    bind: str = "127.0.0.1",
) -> Any:
    from miautrix_itflow_mcp.config import TokenCredential

    return SimpleNamespace(
        transport="http",
        read_only=True,
        bind=bind,
        allowed_hosts=("127.0.0.1:*",),
        allowed_origins=(),
        allowed_sources=sources,
        credentials=(TokenCredential("reader", "a" * 64),),
    )


async def _request(
    app: ASGIApp,
    *,
    peer: tuple[str, int] | None,
    path: str = "/mcp",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, bytes, int]:
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "client": peer,
        "server": ("127.0.0.1", 8765),
    }
    status = 0
    response_body = bytearray()
    receive_count = 0

    async def receive() -> Message:
        nonlocal receive_count
        receive_count += 1
        return {"type": "http.request", "body": b"payload", "more_body": False}

    async def send(message: Message) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    await app(scope, receive, send)
    return status, bytes(response_body), receive_count


@pytest.mark.anyio
async def test_source_allow_refuse_forgery_and_early_body_rejection(caplog) -> None:
    downstream = _Downstream()
    settings = _settings(sources=(ipaddress.ip_network("10.11.0.0/16"),))
    app = _AllowedSourceMiddleware(downstream, settings)
    allowed, _, _ = await _request(app, peer=("10.11.1.20", 9000))
    assert allowed == 200
    refused, body, received = await _request(
        app,
        peer=("10.12.1.20", 9000),
        headers=[(b"x-forwarded-for", b"10.11.1.20")],
    )
    assert refused == 403 and body == b"" and received == 0
    await _request(
        app,
        peer=("10.12.1.20", 9001),
        headers=[(b"x-forwarded-for", b"10.11.1.20")],
    )
    assert downstream.calls == 1
    assert len(caplog.records) == 1
    assert caplog.records[0].args == ("10.12.1.20",)


@pytest.mark.anyio
async def test_source_filter_allows_loopback_bind_and_mapped_ipv4() -> None:
    downstream = _Downstream()
    sources = (ipaddress.ip_network("10.11.0.0/16"),)
    app = _AllowedSourceMiddleware(downstream, _settings(sources=sources, bind="10.13.0.1"))
    mapped, _, _ = await _request(app, peer=("::ffff:10.11.1.20", 9000))
    bind_address, _, _ = await _request(app, peer=("10.13.0.1", 9000))
    loopback, _, _ = await _request(app, peer=("::1", 9000))
    assert mapped == bind_address == loopback == 200
    no_source_list = _AllowedSourceMiddleware(_Downstream(), _settings())
    loopback_with_empty_list, _, _ = await _request(no_source_list, peer=("127.0.0.1", 9000))
    assert loopback_with_empty_list == 200


@pytest.mark.anyio
@pytest.mark.parametrize("peer", [None, ("not-an-ip", 9000)])
async def test_missing_or_invalid_peer_is_refused(peer) -> None:
    app = _AllowedSourceMiddleware(_Downstream(), _settings())
    status, body, received = await _request(app, peer=peer)
    assert status == 403 and body == b"" and received == 0


@pytest.mark.anyio
async def test_source_filter_is_outermost_for_mcp_and_healthz() -> None:
    settings = _settings(sources=(ipaddress.ip_network("10.11.0.0/16"),))
    app_context = SimpleNamespace(settings=settings, api=None, runner=None)
    app = create_http_app(create_server(app_context), settings)  # type: ignore[arg-type]
    denied_mcp, _, body_reads = await _request(app, peer=("10.12.0.5", 1234))
    denied_health, body, _ = await _request(app, peer=("10.12.0.5", 1234), path="/healthz")
    assert denied_mcp == denied_health == 403
    assert body == b"" and body_reads == 0
