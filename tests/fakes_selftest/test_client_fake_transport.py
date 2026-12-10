"""Exercise the shipped HTTP client against fake transport and real loopback HTTP."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.config import Secret, Settings
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import UpstreamRejected, UpstreamUncertain


def config(url: str = "http://fake") -> Settings:
    return Settings(
        itflow_base_url=url,
        itflow_api_key=Secret("fake-test-key"),
        itflow_ca_file=None,
        itflow_timeout_seconds=0.2,
        itflow_approver_user_id=None,
        itflow_status_map={},
        identities_file=Path("identities.toml"),
        stdio_identity="test",
        allowed_client_ids=frozenset({0}),
        allowed_project_ids=None,
        read_only=False,
        db_path=Path("test.db"),
        transport="stdio",
        bind="127.0.0.1",
        port=8765,
        allowed_hosts=(),
        allowed_origins=(),
        identities=(),
        credentials=(),
    )


@pytest.mark.anyio
async def test_httpx_client_write_lost_after_commit_is_uncertain_once() -> None:
    fake = FakeITFlow()
    fake.inject_fault(WriteEndpoint.TICKETS_CREATE, "5xx", after=True)
    async with HttpxITFlowApi(config(), transport=httpx.ASGITransport(app=fake.app)) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.TICKETS_CREATE, {"ticket_subject": "Committed"})
    assert len(fake.requests) == 1
    assert any(row.get("ticket_subject") == "Committed" for row in fake.rows["tickets"])


@pytest.mark.anyio
async def test_httpx_client_connection_refused_is_retryable() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    async with HttpxITFlowApi(config(f"http://127.0.0.1:{port}")) as api:
        with pytest.raises(UpstreamRejected) as exc:
            await api.write(WriteEndpoint.TICKETS_CREATE, {"ticket_subject": "Not sent"})
    assert exc.value.retryable is True


@pytest.mark.anyio
async def test_httpx_client_over_loopback_and_real_post_commit_read_timeout() -> None:
    fake = FakeITFlow(loopback_mode=True)
    fake.seed("clients", client_id=17, client_name="Imaginary")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(fake.app, log_level="critical", access_log=False))
    server_task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.01)
        async with HttpxITFlowApi(config(f"http://127.0.0.1:{port}")) as api:
            assert await api.read(ReadEndpoint.CLIENTS) == [
                {"client_id": 17, "client_name": "Imaginary"}
            ]
            fake.inject_fault(WriteEndpoint.TICKETS_CREATE, "read_timeout")
            with pytest.raises(UpstreamUncertain):
                await api.write(WriteEndpoint.TICKETS_CREATE, {"ticket_subject": "Not committed"})
            assert not any(
                row.get("ticket_subject") == "Not committed" for row in fake.rows["tickets"]
            )
            fake.inject_fault(WriteEndpoint.TICKETS_CREATE, "read_timeout", after=True)
            with pytest.raises(UpstreamUncertain):
                await api.write(WriteEndpoint.TICKETS_CREATE, {"ticket_subject": "Committed"})
            fake.inject_fault(WriteEndpoint.TICKETS_CREATE, "drop", after=True)
            with pytest.raises(UpstreamUncertain):
                await api.write(WriteEndpoint.TICKETS_CREATE, {"ticket_subject": "Dropped"})
        assert len(fake.requests) == 4
        assert any(row.get("ticket_subject") == "Committed" for row in fake.rows["tickets"])
        assert any(row.get("ticket_subject") == "Dropped" for row in fake.rows["tickets"])
    finally:
        server.should_exit = True
        await server_task
