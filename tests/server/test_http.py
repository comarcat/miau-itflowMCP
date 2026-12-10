from __future__ import annotations

import asyncio
import hashlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict

from miautrix_itflow_mcp.config import TokenCredential
from miautrix_itflow_mcp.models import Identity, Role, ToolName, ToolResult
from miautrix_itflow_mcp.ports import AppContext
from miautrix_itflow_mcp.server import create_http_app, create_server, current_identity_name
from miautrix_itflow_mcp.tools import register_tool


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


def _client(url: str, token: str) -> Client:
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
    return Client(streamable_http_client(f"{url}/mcp", http_client=http_client))


@pytest.mark.anyio
async def test_http_auth_healthz_host_origin_and_interleaved_identities() -> None:
    app_context = _app_context()
    mcp = create_server(app_context)

    async def identity_handler(_args: _Args) -> ToolResult:
        await asyncio.sleep(0)
        return ToolResult(ok=True, entity_type="identity", data={"name": current_identity_name()})

    register_tool(
        mcp,
        app_context,
        ToolName.GET_TICKET,
        _Args,
        identity_handler,
        description="Test current caller identity.",
    )
    app = create_http_app(mcp, _settings())
    async with _http_server(app) as url:
        async with httpx2.AsyncClient() as raw:
            no_token = await raw.post(f"{url}/mcp", json={})
            assert no_token.status_code == 401
            invalid_token = await raw.post(
                f"{url}/mcp", json={}, headers={"Authorization": "Bearer invalid-token"}
            )
            assert invalid_token.status_code == 401
            health = await raw.get(f"{url}/healthz")
            assert health.status_code == 200 and health.json() == {"status": "ok"}
            oauth_metadata = await raw.get(f"{url}/.well-known/oauth-authorization-server")
            assert oauth_metadata.status_code == 404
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
        async with alpha, beta:
            alpha_tools, beta_tools = await asyncio.gather(alpha.list_tools(), beta.list_tools())
            assert any(tool.name == "get_ticket" for tool in alpha_tools.tools)
            assert any(tool.name == "get_ticket" for tool in beta_tools.tools)

            async def call(client: Client, expected: str) -> None:
                for _ in range(8):
                    result = await client.call_tool("get_ticket", {})
                    assert result.structured_content["data"]["name"] == expected

            await asyncio.gather(call(alpha, "alpha"), call(beta, "beta"))
