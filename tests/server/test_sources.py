from __future__ import annotations

import ipaddress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import miautrix_itflow_mcp.server as server_module
from miautrix_itflow_mcp.config import hash_token, load_settings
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
        gui_enabled=False,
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
@pytest.mark.parametrize("peer", [None, ("not-an-ip", 9000), ("fe80::1%eth0", 9000)])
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


def _route_table(app: ASGIApp) -> list[tuple[str, tuple[str, ...]]]:
    current = app
    while hasattr(current, "app"):
        current = current.app
    return [
        (route.path, tuple(sorted(route.methods or ())))
        for route in current.routes
        if isinstance(route, Route)
    ]


@pytest.mark.anyio
async def test_disabled_gui_adds_no_routes_and_preserves_current_route_table(
    tmp_path: Path,
) -> None:
    identity_file = tmp_path / "identities.toml"
    identity_file.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hash_token('FAKE-route-table-token')}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.invalid",
        "ITFLOW_HOST_HEADER": "itflow.invalid",
        "ITFLOW_API_KEY": "FAKE-process-api-key",
        "MCP_IDENTITIES_FILE": str(identity_file),
        "MCP_STDIO_IDENTITY": "reader",
        "MCP_ALLOWED_CLIENT_IDS": "0",
        "MCP_DB_PATH": str(tmp_path / "operations.sqlite3"),
        "MCP_TRANSPORT": "http",
    }
    assert "MCP_GUI_ENABLED" not in environment
    settings = load_settings(environment)
    assert settings.gui_enabled is False
    context = SimpleNamespace(settings=settings, api=None, runner=None)
    app = create_http_app(create_server(context), settings)  # type: ignore[arg-type]
    assert _route_table(app) == [
        ("/mcp", ("GET", "HEAD")),
        ("/mcp", ()),
        ("/healthz", ("GET", "HEAD")),
    ]
    status, body, _ = await _request(app, peer=("127.0.0.1", 9000), path="/")
    assert status == 404 and body == b"Not Found"


@pytest.mark.anyio
async def test_panel_routes_share_host_origin_checks_and_ignore_mcp_bearer_tokens() -> None:
    from miautrix_itflow_mcp.config import hash_token

    settings = _settings()
    settings.gui_enabled = True
    settings.allowed_hosts = ("panel.example",)
    settings.allowed_origins = ("https://panel.example",)
    settings.credentials = (type(settings.credentials[0])("reader", hash_token("valid-token")),)
    context = SimpleNamespace(settings=settings, api=None, runner=None)
    app = create_http_app(create_server(context), settings)  # type: ignore[arg-type]

    invalid_host, _, _ = await _request(
        app,
        peer=("127.0.0.1", 9000),
        path="/api/settings",
        headers=[(b"host", b"attacker.example")],
    )
    invalid_origin, _, _ = await _request(
        app,
        peer=("127.0.0.1", 9000),
        path="/api/settings",
        headers=[(b"host", b"panel.example"), (b"origin", b"https://attacker.example")],
    )
    bearer_panel, body, _ = await _request(
        app,
        peer=("127.0.0.1", 9000),
        path="/api/settings",
        headers=[(b"host", b"panel.example"), (b"authorization", b"Bearer valid-token")],
    )
    assert invalid_host == 421
    assert invalid_origin == 403
    assert bearer_panel == 401 and body == b'{"error":"unauthorized"}'


@pytest.mark.anyio
async def test_source_filter_refuses_websockets_for_allowed_and_denied_peers() -> None:
    settings = _settings(sources=(ipaddress.ip_network("10.11.0.0/16"),))
    downstream = _Downstream()
    app = _AllowedSourceMiddleware(downstream, settings)

    async def websocket(peer: tuple[str, int]) -> list[Message]:
        messages: list[Message] = []
        scope: Scope = {"type": "websocket", "client": peer, "headers": []}

        async def receive() -> Message:
            return {"type": "websocket.connect"}

        async def send(message: Message) -> None:
            messages.append(message)

        await app(scope, receive, send)
        return messages

    assert await websocket(("10.11.1.5", 9000)) == [{"type": "websocket.close", "code": 1008}]
    assert await websocket(("10.12.1.5", 9000)) == [{"type": "websocket.close", "code": 1008}]
    assert downstream.calls == 0


@pytest.mark.anyio
async def test_source_refusal_logs_have_a_global_budget(monkeypatch, caplog) -> None:
    monkeypatch.setattr(server_module, "_SOURCE_GLOBAL_LOG_LIMIT", 2)
    settings = _settings(sources=(ipaddress.ip_network("10.11.0.0/16"),))
    app = _AllowedSourceMiddleware(_Downstream(), settings)
    caplog.set_level("WARNING", logger="miautrix_itflow_mcp.server")

    for index in range(4):
        await _request(app, peer=(f"10.12.0.{index + 1}", 9000))

    address_lines = [record for record in caplog.records if record.args]
    assert len(address_lines) == 2
    assert all(len(record.args) == 1 for record in address_lines)

    with monkeypatch.context() as patcher:
        patcher.setattr(
            server_module.time,
            "monotonic",
            lambda: app._log_window_started + 61,
        )
        app._log_refusal("10.12.0.20")
    assert any("Suppressed 2" in record.message for record in caplog.records)
