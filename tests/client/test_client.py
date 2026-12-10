from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.config import Secret, Settings
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain


def settings() -> Settings:
    return Settings(
        itflow_base_url="https://example.invalid",
        itflow_api_key=Secret("fake-test-key"),
        itflow_ca_file=None,
        itflow_timeout_seconds=1,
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


def transport_for(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def no_sleep(_: float) -> None:
    return None


@pytest.mark.anyio
async def test_read_parses_data_and_exact_no_results_message() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "fake-test-key"
        assert "fake-test-key" not in str(request.url)
        if request.url.params.get("offset", "0") == "0":
            return httpx.Response(200, json={"success": "True", "count": "1", "data": [{"id": 1}]})
        return httpx.Response(
            200,
            json={
                "success": "False",
                "message": (
                    "No resource (for this client and company) with the specified parameter(s)."
                ),
            },
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        assert await api.read(ReadEndpoint.CLIENTS) == [{"id": 1}]
        assert await api.read(ReadEndpoint.CLIENTS, {"offset": 1}) == []


@pytest.mark.anyio
async def test_other_false_read_is_rejected_without_upstream_message() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": "False", "message": "secret upstream detail"})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert caught.value.code is ErrorCode.UPSTREAM_REJECTED
    assert "secret upstream detail" not in repr(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (400, {"success": "False"}, UpstreamRejected),
        (401, {"success": "False"}, UpstreamRejected),
        (403, {"success": "False"}, UpstreamRejected),
        (404, {"success": "False"}, UpstreamRejected),
        (405, {"success": "False"}, UpstreamRejected),
        (429, {"success": "False"}, UpstreamRejected),
        (500, {"success": "True", "count": 1}, UpstreamUncertain),
        (302, {"success": "True", "count": 1}, UpstreamUncertain),
        (200, {"success": "False", "message": "upstream secret"}, UpstreamRejected),
        (200, {"success": "True", "count": 1}, UpstreamUncertain),
    ],
)
async def test_post_classification_and_single_attempt(
    status: int, payload: dict[str, Any], error: type[Exception]
) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json=payload)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(error):
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})
    assert calls == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.ConnectError("fake"), UpstreamRejected),
        (httpx.ConnectTimeout("fake"), UpstreamRejected),
        (httpx.PoolTimeout("fake"), UpstreamRejected),
        (httpx.ReadTimeout("fake"), UpstreamUncertain),
        (httpx.ReadError("fake"), UpstreamUncertain),
    ],
)
async def test_post_transport_failures_are_classified_once(
    failure: httpx.TransportError, error: type[Exception]
) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise failure

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(error):
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})
    assert calls == 1


@pytest.mark.anyio
async def test_creation_result_normalizes_ints_and_success_boolean() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"success": True, "count": "1", "data": [{"insert_id": "42"}]}
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        result = await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})
    assert result.insert_id == 42
    assert result.count == 1


@pytest.mark.anyio
async def test_write_excludes_key_fields_and_html_challenge_is_uncertain() -> None:
    seen_body: dict[str, Any] = {}
    secret = "fake-test-key"

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_body
        seen_body = json.loads(request.content)
        return httpx.Response(
            200,
            text=f"<html>{secret} Cloudflare challenge</html>",
            headers={"content-type": "text/html"},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain) as caught:
            await api.write(
                WriteEndpoint.PROJECTS_CREATE,
                {"project_name": "test", "api_key": secret},
            )
    assert "api_key" not in seen_body
    assert secret not in str(caught.value)
    assert secret not in repr(caught.value)
    assert secret not in str(caught.value.__cause__)


@pytest.mark.anyio
async def test_get_retries_and_read_all_halts_when_offset_is_ignored() -> None:
    calls = 0
    sleeps: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"success": True, "data": [{"id": i} for i in range(100)]})

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=sleep) as api:
        with pytest.raises(AppError, match="pagination"):
            await api.read_all(ReadEndpoint.CLIENTS, max_items=1000)
    assert calls == 2


@pytest.mark.anyio
async def test_retry_after_is_capped_and_get_retried() -> None:
    calls = 0
    delays: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "100"}, json={})
        return httpx.Response(200, json={"success": "True", "data": []})

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=sleep) as api:
        assert await api.read(ReadEndpoint.CLIENTS) == []
    assert calls == 2
    assert delays == [10]
