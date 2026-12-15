from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from tests.client.test_client import no_sleep
from tests.client.test_client import settings as client_settings

from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.config import Secret, Settings, TokenCredential, hash_token
from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.identity import Identity, StdioIdentityProvider
from miautrix_itflow_mcp.models import Role, ToolName
from miautrix_itflow_mcp.policy import DefaultPolicy
from miautrix_itflow_mcp.runner import OperationRunner
from miautrix_itflow_mcp.runtime import (
    RuntimeITFlowApi,
    RuntimeSnapshot,
)
from miautrix_itflow_mcp.server import (
    StaticTokenVerifier,
    _BearerIdentityMiddleware,
    _RequestGenerationMiddleware,
)
from miautrix_itflow_mcp.storage import Database

FAKE_TOKEN = "FAKE-runtime-generation-token"
OLD_KEY = "FAKE-old-per-identity-api-key"
NEW_KEY = "FAKE-new-per-identity-api-key"


def _settings(*, api_key: str = "FAKE-process-api-key") -> Settings:
    identity = Identity("reader", Role.READER, frozenset({0}), None, None)
    base = client_settings()
    return replace(
        base,
        itflow_api_key=Secret(api_key),
        identities_file=Path("identities.toml"),
        stdio_identity="reader",
        allowed_client_ids=frozenset({0}),
        db_path=Path("operations.sqlite3"),
        transport="http",
        bind="127.0.0.1",
        port=8765,
        allowed_hosts=("127.0.0.1:8765",),
        allowed_origins=(),
        identities=(identity,),
        credentials=(TokenCredential("reader", hash_token(FAKE_TOKEN)),),
    )


@pytest.mark.anyio
async def test_in_flight_post_keeps_its_key_and_is_not_replayed_after_rotation() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    seen_keys: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_keys.append(request.headers["X-API-Key"])
        if len(seen_keys) == 1:
            started.set()
            await release.wait()
        return httpx.Response(200, json={"success": "true", "count": "1"})

    transport = httpx.MockTransport(handler)
    runtime = RuntimeSnapshot(
        _settings(),
        {"reader": OLD_KEY},
        client_factory=lambda settings, key: HttpxITFlowApi(
            settings, api_key=key, transport=transport, sleep=no_sleep
        ),
    )
    api = RuntimeITFlowApi(runtime)
    old_client = None
    try:
        async with runtime.pin():
            with runtime.bind_identity("reader"):
                old_client = runtime.api_for_active_identity()
                write = asyncio.create_task(api.write(WriteEndpoint.TICKETS_UPDATE, {"id": 9}))
                await started.wait()
                await runtime.replace(_settings(), {"reader": NEW_KEY})
                assert not old_client._client.is_closed
                release.set()
                await write
        assert old_client is not None and old_client._client.is_closed
        async with runtime.pin():
            with runtime.bind_identity("reader"):
                await api.write(WriteEndpoint.TICKETS_UPDATE, {"id": 10})
        assert seen_keys == [OLD_KEY, NEW_KEY]
    finally:
        release.set()
        await runtime.close()


@pytest.mark.anyio
async def test_authenticated_request_pins_generation_and_revocation_hits_next() -> None:
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def app(_scope, _receive, send) -> None:
        entered.set()
        await finish.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    runtime = RuntimeSnapshot(_settings())
    guarded = _RequestGenerationMiddleware(
        _BearerIdentityMiddleware(app, StaticTokenVerifier(runtime), runtime), runtime
    )
    transport = httpx.ASGITransport(app=guarded)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            request = asyncio.create_task(
                client.post("/mcp", headers={"Authorization": f"Bearer {FAKE_TOKEN}"})
            )
            await entered.wait()
            old_settings = _settings()
            await runtime.replace(replace(old_settings, identities=(), credentials=()), {})
            finish.set()
            assert (await request).status_code == 200
            revoked = await client.post("/mcp", headers={"Authorization": f"Bearer {FAKE_TOKEN}"})
            assert revoked.status_code == 401
    finally:
        finish.set()
        await runtime.close()


@pytest.mark.anyio
async def test_published_generation_proof_ignores_pinned_request_generation() -> None:
    settings = _settings()
    runtime = RuntimeSnapshot(settings)
    updated = replace(settings, read_only=not settings.read_only)
    try:
        async with runtime.pin():
            await runtime.replace(updated, {})
            # Request-bound reads stay on the old lease; reload proof sees publication.
            assert runtime.current() is settings
            assert runtime.published_generation_matches(updated, {})
            assert not runtime.published_generation_matches(settings, {})
            assert not runtime.published_generation_matches(updated, {"reader": "FAKE-wrong-key"})
        assert runtime.current() == updated
    finally:
        await runtime.close()


@pytest.mark.anyio
async def test_denials_are_audited_under_pinned_old_and_current_generations(tmp_path: Path) -> None:
    settings = _settings()
    database = Database(tmp_path / "runtime-audit.sqlite3")
    await database.start()
    runtime = RuntimeSnapshot(settings)
    runner = OperationRunner(
        StdioIdentityProvider(runtime),
        DefaultPolicy(runtime, database),
        RuntimeITFlowApi(runtime),
        database,
        runtime=runtime,
    )

    async def unexpected_prepare(_identity, _reference):
        raise AssertionError("authorization should refuse before prepare")

    try:
        async with runtime.pin():
            await runtime.replace(settings, {})
            old_denial = await runner.mutate(
                ToolName.CREATE_PROJECT,
                "fake-old-generation-denial",
                {},
                unexpected_prepare,
            )
        new_denial = await runner.mutate(
            ToolName.CREATE_PROJECT,
            "fake-current-generation-denial",
            {},
            unexpected_prepare,
        )
        assert not old_denial.ok and old_denial.error is not None
        assert not new_denial.ok and new_denial.error is not None
        assert old_denial.error.code.value == new_denial.error.code.value == "forbidden"
        rows = await database.admin_read(
            lambda db: db.execute("SELECT outcome FROM audit ORDER BY id").fetchall()
        )
        assert [row[0] for row in rows] == ["denied", "denied"]
    finally:
        await runner.shutdown()
        await runtime.close()
        await database.close()
