from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
import trustme
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, ConfigDict

import miautrix_itflow_mcp.server as server_module
from miautrix_itflow_mcp.__main__ import _create_http_server, _load_tls_context
from miautrix_itflow_mcp.config import TokenCredential
from miautrix_itflow_mcp.errors import AppError
from miautrix_itflow_mcp.models import Identity, Role, ToolResult
from miautrix_itflow_mcp.ports import AppContext
from miautrix_itflow_mcp.server import (
    create_http_app,
    create_server,
    current_identity_name,
    transport_security,
)


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Runner:
    async def read(self, tool, call):
        identity = Identity("test", Role.READER, frozenset({0}))
        outcome = await call(identity)
        return ToolResult(ok=True, entity_type=outcome.entity_type, data=outcome.data)


def _settings() -> Any:
    return SimpleNamespace(
        transport="http",
        read_only=True,
        bind="127.0.0.1",
        allowed_hosts=("127.0.0.1:*", "localhost:*"),
        allowed_origins=("http://trusted.test",),
        allowed_sources=(),
        credentials=(
            TokenCredential("alpha", hashlib.sha256(b"alpha-token").hexdigest()),
            TokenCredential("beta", hashlib.sha256(b"beta-token").hexdigest()),
        ),
    )


def _app_context() -> AppContext:
    settings = _settings()
    return cast(AppContext, SimpleNamespace(settings=settings, api=None, runner=_Runner()))


@asynccontextmanager
async def _http_server(app: Any) -> AsyncIterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def _client(url: str, token: str, *, origin: str | None = None) -> Client:
    headers = {"Authorization": f"Bearer {token}"}
    if origin is not None:
        headers["Origin"] = origin
    http_client = httpx2.AsyncClient(headers=headers)
    return Client(streamable_http_client(f"{url}/mcp", http_client=http_client))


def test_bearer_refusal_log_cap_is_process_wide_and_thread_safe(monkeypatch, caplog) -> None:
    from miautrix_itflow_mcp.server import _BearerIdentityMiddleware

    monkeypatch.setattr(server_module, "_bearer_log_window_started", time.monotonic())
    monkeypatch.setattr(server_module, "_bearer_logged_in_window", 0)
    monkeypatch.setattr(server_module, "_bearer_suppressed_in_window", 0)
    first = _BearerIdentityMiddleware(lambda *_args: None, object())
    second = _BearerIdentityMiddleware(lambda *_args: None, object())

    with (
        caplog.at_level(logging.WARNING, logger="miautrix_itflow_mcp.server"),
        ThreadPoolExecutor(max_workers=12) as pool,
    ):
        list(pool.map(lambda index: (first, second)[index % 2]._log_refusal(), range(120)))

    records = [
        item for item in caplog.records if item.message == "Refused HTTP Bearer authentication."
    ]
    assert len(records) == server_module._BEARER_GLOBAL_LOG_LIMIT == 60
    assert server_module._bearer_suppressed_in_window == 60


@pytest.mark.anyio
async def test_http_auth_healthz_host_origin_and_interleaved_identities(caplog) -> None:
    assert transport_security(_settings()).allowed_origins == ["http://trusted.test"]
    app_context = _app_context()
    mcp = create_server(app_context)

    async def identity_handler() -> ToolResult:
        await asyncio.sleep(0)
        return ToolResult(ok=True, entity_type="identity", data={"name": current_identity_name()})

    mcp.add_tool(
        identity_handler,
        name="probe_tenant",
        description="Test current caller identity.",
        structured_output=True,
    )
    app = create_http_app(mcp, _settings())
    async with _http_server(app) as url:
        async with httpx2.AsyncClient() as raw:
            caplog.clear()
            no_token = await raw.post(f"{url}/mcp", json={})
            assert no_token.status_code == 401
            assert no_token.headers["www-authenticate"] == "Bearer"
            invalid_token = await raw.post(
                f"{url}/mcp", json={}, headers={"Authorization": "Bearer invalid-token"}
            )
            assert invalid_token.status_code == 401
            refused_records = [
                record
                for record in caplog.records
                if record.message == "Refused HTTP Bearer authentication."
            ]
            assert len(refused_records) == 2
            assert "invalid-token" not in caplog.text and "alpha-token" not in caplog.text
            get_response = await raw.get(
                f"{url}/mcp", headers={"Authorization": "Bearer alpha-token"}
            )
            assert get_response.status_code == 405
            assert get_response.headers["allow"] == "POST"
            health = await raw.get(f"{url}/healthz")
            assert health.status_code == 200 and health.json() == {"status": "ok"}
            oauth_metadata = await raw.get(f"{url}/.well-known/oauth-authorization-server")
            assert oauth_metadata.status_code == 404
            too_large = await raw.post(
                f"{url}/mcp",
                content=b"x" * (1_048_577),
                headers={"Authorization": "Bearer alpha-token", "Content-Type": "application/json"},
            )
            assert too_large.status_code == 413
            bad_host = await raw.post(
                f"{url}/mcp",
                json={},
                headers={"Host": "bad.example", "Authorization": "Bearer alpha-token"},
            )
            assert bad_host.status_code == 421
            bad_origin = await raw.post(
                f"{url}/mcp",
                json={},
                headers={"Origin": "https://bad.example", "Authorization": "Bearer alpha-token"},
            )
            assert bad_origin.status_code == 403

        alpha = _client(url, "alpha-token")
        beta = _client(url, "beta-token")
        bad_origin_client = _client(url, "alpha-token", origin="https://bad.example")
        with pytest.raises(BaseExceptionGroup) as origin_failure:
            async with bad_origin_client as denied:
                await denied.list_tools()
        assert any(
            isinstance(error, MCPError)
            for group in origin_failure.value.exceptions
            for error in (group.exceptions if isinstance(group, BaseExceptionGroup) else (group,))
        )
        async with alpha, beta:
            alpha_tools, beta_tools = await asyncio.gather(alpha.list_tools(), beta.list_tools())
            assert any(tool.name == "probe_tenant" for tool in alpha_tools.tools)
            assert any(tool.name == "probe_tenant" for tool in beta_tools.tools)

            async def call(client: Client, expected: str) -> None:
                for _ in range(8):
                    result = await client.call_tool("probe_tenant", {})
                    assert result.structured_content["data"]["name"] == expected

            await asyncio.gather(call(alpha, "alpha"), call(beta, "beta"))


@pytest.mark.anyio
async def test_tls_server_requires_trust_and_rejects_plain_http(tmp_path) -> None:
    ca = trustme.CA()
    cert = ca.issue_cert("127.0.0.1")
    cert_path, key_path, ca_path = tmp_path / "cert.pem", tmp_path / "key.pem", tmp_path / "ca.pem"
    cert.cert_chain_pems[0].write_to_path(cert_path)
    cert.private_key_pem.write_to_path(key_path)
    ca.cert_pem.write_to_path(ca_path)
    settings = _settings()
    settings.tls_cert_file = cert_path
    settings.tls_key_file = key_path
    settings.port = 0
    app_context = _app_context()
    mcp = create_server(app_context)
    tls_context = _load_tls_context(settings)
    assert tls_context is not None
    import ssl

    assert tls_context.minimum_version is ssl.TLSVersion.TLSv1_2
    server = _create_http_server(mcp, settings, tls_context=tls_context)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.01)
    try:
        import ssl

        trusted = httpx2.AsyncClient(verify=ssl.create_default_context(cafile=str(ca_path)))
        async with trusted:
            response = await trusted.get(f"https://127.0.0.1:{port}/healthz")
            assert response.status_code == 200
        async with httpx2.AsyncClient() as untrusted:
            with pytest.raises(httpx2.HTTPError):
                await untrusted.get(f"https://127.0.0.1:{port}/healthz")
            with pytest.raises(httpx2.HTTPError):
                await untrusted.get(f"http://127.0.0.1:{port}/healthz")
    finally:
        server.should_exit = True
        await task


def test_invalid_tls_certificate_fails_closed_with_safe_message(tmp_path, monkeypatch) -> None:
    import miautrix_itflow_mcp.server as server_module

    settings = _settings()
    settings.tls_cert_file = tmp_path / "invalid-cert.pem"
    settings.tls_key_file = tmp_path / "invalid-key.pem"
    monkeypatch.setattr(
        server_module, "create_http_app", lambda _mcp, _settings: lambda *_args: None
    )
    with pytest.raises(AppError, match="certificate or key could not be loaded"):
        _load_tls_context(settings)


@pytest.mark.anyio
async def test_identity_context_is_cleared_after_request() -> None:
    from starlette.responses import PlainTextResponse
    from starlette.types import Scope

    from miautrix_itflow_mcp.server import StaticTokenVerifier, _BearerIdentityMiddleware

    settings = _settings()
    captured = []

    async def downstream(scope, receive, send) -> None:
        captured.append(current_identity_name())
        await PlainTextResponse("ok")(scope, receive, send)

    middleware = _BearerIdentityMiddleware(downstream, StaticTokenVerifier(settings))
    scope: Scope = {
        "type": "http",
        "path": "/mcp",
        "method": "POST",
        "headers": [(b"authorization", b"Bearer alpha-token")],
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message):
        return None

    await middleware(scope, receive, send)
    assert captured == ["alpha"]
    assert current_identity_name() is None


@pytest.mark.parametrize(
    ("bind", "expected"),
    [("localhost", "127.0.0.1"), ("127.0.0.1", "127.0.0.1"), ("::1", "::1")],
)
def test_http_server_uses_normalized_loopback_bind(monkeypatch, bind: str, expected: str) -> None:
    import miautrix_itflow_mcp.server as server_module

    settings = SimpleNamespace(
        bind=bind,
        port=9321,
        tls_cert_file=None,
        tls_key_file=None,
    )
    monkeypatch.setattr(
        server_module, "create_http_app", lambda _mcp, _settings: lambda *_args: None
    )
    server = _create_http_server(object(), settings, tls_context=None)
    assert server.config.host == expected
    assert server.config.port == 9321
    assert server.config.access_log is False
    assert server.config.proxy_headers is False
    from miautrix_itflow_mcp.__main__ import HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS

    assert server.config.timeout_graceful_shutdown == HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS


def test_http_server_refuses_exposed_bind_without_tls() -> None:
    settings = SimpleNamespace(bind="10.11.1.30", port=8765, tls_cert_file=None, tls_key_file=None)
    with pytest.raises(AppError, match="network listener requires"):
        _create_http_server(object(), settings, tls_context=None)


@pytest.mark.parametrize("bind", ["localhost", "127.0.0.1", "::1"])
def test_tls_loader_accepts_loopback_with_certificate_files(tmp_path, bind: str) -> None:
    authority = trustme.CA()
    cert = authority.issue_cert("localhost", "127.0.0.1", "::1")
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert.cert_chain_pems[0].write_to_path(cert_file)
    cert.private_key_pem.write_to_path(key_file)
    context = _load_tls_context(
        SimpleNamespace(bind=bind, tls_cert_file=cert_file, tls_key_file=key_file)
    )
    assert context is not None


def test_http_app_is_stateless(monkeypatch) -> None:
    from starlette.applications import Starlette

    import miautrix_itflow_mcp.server as server_module

    captured = {}

    class FakeMCP:
        def streamable_http_app(self, **kwargs):
            captured.update(kwargs)
            return Starlette()

    server_module.create_http_app(FakeMCP(), _settings())  # type: ignore[arg-type]
    assert captured["stateless_http"] is True
