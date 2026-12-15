from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import logging
import ssl
import threading
import traceback
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from miautrix_itflow_mcp import client as client_module
from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.config import Secret, Settings
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain


def settings() -> Settings:
    return Settings(
        itflow_base_url="https://example.invalid",
        itflow_api_key=Secret("fake-test-key"),
        itflow_host_header="flow.miautrix.tech",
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


def configured_settings(**changes: Any) -> Settings:
    return replace(settings(), **changes)


def transport_for(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def no_sleep(_: float) -> None:
    return None


@pytest.mark.anyio
async def test_read_errors_distinguish_transport_failure_from_answered_520() -> None:
    async def disconnected(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private connection diagnostic")

    async with HttpxITFlowApi(
        settings(), transport=transport_for(disconnected), sleep=no_sleep
    ) as api:
        with pytest.raises(AppError) as connection_error:
            await api.read(ReadEndpoint.CLIENTS)
    assert connection_error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert connection_error.value.retryable is True
    assert connection_error.value.message == "Could not reach ITFlow."
    assert "private connection diagnostic" not in str(connection_error.value)

    async def html_520(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            520,
            text="private proxy page",
            headers={"content-type": "text/html"},
        )

    async with HttpxITFlowApi(
        settings(), transport=transport_for(html_520), sleep=no_sleep, jitter=lambda *_: 0
    ) as api:
        with pytest.raises(AppError) as answered_error:
            await api.read(ReadEndpoint.CLIENTS)
    assert answered_error.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert answered_error.value.retryable is True
    assert answered_error.value.message == "ITFlow answered with an error."
    assert "private proxy page" not in str(answered_error.value)


@pytest.mark.anyio
async def test_malformed_gzip_error_drops_httpx_request_from_exception_chain() -> None:
    secret = "fake-test-key"

    async def malformed_gzip(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"not a gzip stream",
            headers={"content-encoding": "gzip"},
        )

    async with HttpxITFlowApi(
        settings(), transport=transport_for(malformed_gzip), sleep=no_sleep
    ) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)

    error = caught.value
    assert error.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert error.retryable is True
    assert error.message == "ITFlow answered with an error."
    chain = []
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        chain.append(current)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert all(not isinstance(item, (httpx.Request, httpx.Headers)) for item in chain)
    assert secret not in repr(error)
    assert secret not in "".join(repr(item) for item in chain)


@pytest.mark.anyio
async def test_read_parses_data_and_exact_no_results_message() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "fake-test-key"
        assert request.headers["Host"] == "flow.miautrix.tech"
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
async def test_localhost_configuration_connects_to_pinned_ipv4_literal() -> None:
    configured = configured_settings(itflow_base_url="http://127.0.0.1")
    destinations: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        destinations.append(request.url.host)
        assert request.headers["Host"] == "flow.miautrix.tech"
        return httpx.Response(200, json={"success": True, "count": 0, "data": []})

    async with HttpxITFlowApi(configured, transport=transport_for(handler)) as api:
        assert "127.0.0.1" in api._base_url
        assert "localhost" not in api._base_url
        await api.read(ReadEndpoint.CLIENTS)
    assert destinations == ["127.0.0.1"]


@pytest.mark.anyio
async def test_read_does_not_follow_redirect_to_public_host() -> None:
    requested: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(
            301, headers={"location": "https://flow.miautrix.tech/api/v1/clients/read.php"}
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert len(requested) == 1


@pytest.mark.anyio
async def test_process_request_slots_cap_concurrent_upstream_calls() -> None:
    entered = 0
    peak = 0
    release = asyncio.Event()
    enough = asyncio.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal entered, peak
        entered += 1
        peak = max(peak, entered)
        if entered == 4:
            enough.set()
        await release.wait()
        entered -= 1
        return httpx.Response(200, json={"success": True, "count": 0, "data": []})

    transport = transport_for(handler)
    async with (
        HttpxITFlowApi(settings(), transport=transport) as api1,
        HttpxITFlowApi(settings(), transport=transport) as api2,
    ):
        calls = [
            asyncio.create_task((api1 if index % 2 else api2).read(ReadEndpoint.CLIENTS))
            for index in range(8)
        ]
        await asyncio.wait_for(enough.wait(), timeout=1)
        assert peak == 4
        release.set()
        await asyncio.gather(*calls)
    assert peak == 4


@pytest.mark.anyio
async def test_process_request_slots_are_shared_between_event_loops() -> None:
    active = 0
    peak = 0
    lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active >= 4:
                entered.set()
        await asyncio.to_thread(release.wait)
        with lock:
            active -= 1
        return httpx.Response(200, json={"success": True, "count": 0, "data": []})

    transport = transport_for(handler)

    def worker() -> None:
        async def run() -> None:
            async with HttpxITFlowApi(settings(), transport=transport) as api:
                await api.read(ReadEndpoint.CLIENTS)

        asyncio.run(run())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    assert await asyncio.to_thread(entered.wait, 2)
    await asyncio.sleep(0.05)
    with lock:
        assert active == 4 and peak == 4
    release.set()
    for thread in threads:
        await asyncio.to_thread(thread.join, 3)
        assert not thread.is_alive()
    assert peak == 4


@pytest.mark.anyio
async def test_write_that_times_out_waiting_for_a_slot_is_never_sent() -> None:
    settings_with_long_read_deadline = configured_settings(itflow_timeout_seconds=0.5)
    settings_with_short_write_deadline = configured_settings(itflow_timeout_seconds=0.02)
    release = asyncio.Event()
    entered = 0
    posts = 0
    enough = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal entered, posts
        if request.method == "POST":
            posts += 1
            return httpx.Response(200, json={"success": True, "count": 1})
        entered += 1
        if entered == 4:
            enough.set()
        await release.wait()
        return httpx.Response(200, json={"success": True, "count": 0, "data": []})

    transport = transport_for(handler)
    async with (
        HttpxITFlowApi(settings_with_long_read_deadline, transport=transport) as read_api,
        HttpxITFlowApi(settings_with_short_write_deadline, transport=transport) as write_api,
    ):
        reads = [asyncio.create_task(read_api.read(ReadEndpoint.CLIENTS)) for _ in range(4)]
        await asyncio.wait_for(enough.wait(), timeout=1)
        with pytest.raises(UpstreamRejected):
            await write_api.write(WriteEndpoint.PROJECTS_UPDATE, {"project_id": 1})
        assert posts == 0
        release.set()
        await asyncio.gather(*reads, return_exceptions=True)


@pytest.mark.anyio
async def test_document_listing_has_a_total_response_byte_limit(monkeypatch) -> None:
    monkeypatch.setattr(client_module, "_MAX_DOCUMENT_LIST_BYTES", 80)

    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": True, "count": 1, "data": [{"document_id": 1, "text": "x" * 100}]},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler)) as api:
        with pytest.raises(AppError, match="document listing reached its response-size limit"):
            await api.read_all(ReadEndpoint.DOCUMENTS)


@pytest.mark.anyio
async def test_document_listing_stops_streaming_at_remaining_byte_budget(monkeypatch) -> None:
    monkeypatch.setattr(client_module, "_MAX_DOCUMENT_LIST_BYTES", 80)
    consumed = 0

    class OversizedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal consumed
            for _ in range(256):
                chunk = b"x" * 4096
                consumed += len(chunk)
                yield chunk

        async def aclose(self) -> None:
            return None

    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=OversizedStream(),
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler)) as api:
        with pytest.raises(AppError, match="document listing reached its response-size limit"):
            await api.read_all(ReadEndpoint.DOCUMENTS)
    assert consumed < 256 * 4096


@pytest.mark.anyio
async def test_document_listing_charges_transient_response_bytes(monkeypatch) -> None:
    monkeypatch.setattr(client_module, "_MAX_DOCUMENT_LIST_BYTES", 100)
    calls = 0
    consumed = 0

    class TransientStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal consumed
            chunk = b"x" * 60
            consumed += len(chunk)
            yield chunk

        async def aclose(self) -> None:
            return None

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, headers={"content-type": "text/plain"}, stream=TransientStream())

    async with HttpxITFlowApi(
        settings(), transport=transport_for(handler), jitter=lambda _low, _high: 0
    ) as api:
        with pytest.raises(AppError, match="document listing reached its response-size limit"):
            await api.read_all(ReadEndpoint.DOCUMENTS)
    assert calls == 2
    # HTTPX can receive one yielded transport chunk past the remaining budget, but
    # the client debits it and refuses before issuing a third request.
    assert consumed <= 160


@pytest.mark.anyio
async def test_document_listing_counts_partial_bytes_from_failing_streams(monkeypatch) -> None:
    monkeypatch.setattr(client_module, "_MAX_DOCUMENT_LIST_BYTES", 128 * 1024)
    consumed = 0
    requests = 0

    class FailingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal consumed
            for _ in range(3):
                chunk = b"x" * (16 * 1024)
                consumed += len(chunk)
                yield chunk
            raise httpx.ReadError("synthetic mid-stream failure")

        async def aclose(self) -> None:
            return None

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(503, stream=FailingStream())

    async with HttpxITFlowApi(
        settings(), transport=transport_for(handler), jitter=lambda _low, _high: 0
    ) as api:
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.DOCUMENTS)
    assert caught.value.code is ErrorCode.PRECONDITION_FAILED
    assert consumed <= 128 * 1024 + 16 * 1024
    assert requests == 3


@pytest.mark.anyio
async def test_listing_attempt_uses_the_shorter_request_deadline() -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.08)
        return httpx.Response(200, json={"success": True, "data": []})

    started = asyncio.get_running_loop().time()
    async with HttpxITFlowApi(
        configured_settings(itflow_timeout_seconds=0.05),
        transport=transport_for(handler),
        jitter=lambda _low, _high: 0,
        sleep=no_sleep,
    ) as api:
        api._total_timeout = 0.05
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.DOCUMENTS)
    elapsed = asyncio.get_running_loop().time() - started
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert calls > 1
    assert elapsed < 0.35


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
    ("content", "content_type", "message"),
    [
        (
            b'{"success":"False","message":"private upstream text"}',
            "application/json",
            "ITFlow refused the request.",
        ),
        (b"<html>private proxy text</html>", "text/html", "An intermediary refused the request."),
        (
            b'{"error":"private proxy text"}',
            "application/json",
            "An intermediary refused the request.",
        ),
    ],
)
async def test_read_denial_distinguishes_itflow_from_intermediary_without_body(
    content: bytes, content_type: str, message: str
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=content, headers={"content-type": content_type})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)

    assert caught.value.code is ErrorCode.UPSTREAM_DENIED
    assert caught.value.message == message
    assert "private" not in str(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("content", "content_type", "message"),
    [
        (
            b'{"success":"False","message":"private upstream text"}',
            "application/json",
            "ITFlow refused the request.",
        ),
        (b"<html>private proxy text</html>", "text/html", "An intermediary refused the request."),
    ],
)
async def test_write_denial_distinguishes_itflow_from_intermediary_without_retry(
    content: bytes, content_type: str, message: str
) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, content=content, headers={"content-type": content_type})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "fake"})

    assert calls == 1
    assert caught.value.code is ErrorCode.UPSTREAM_DENIED
    assert caught.value.message == message


@pytest.mark.anyio
@pytest.mark.parametrize("success", [{}, {"success": None}, {"success": "weird"}])
async def test_read_unknown_success_is_unavailable_not_rejected(success: dict[str, Any]) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**success, "data": []})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


@pytest.mark.anyio
async def test_null_data_is_only_an_empty_task_listing() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": None})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        assert await api.read(ReadEndpoint.TASKS, {"ticket_id": 1}) == []

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "payload", "error", "code"),
    [
        (400, {"success": "False"}, UpstreamRejected, ErrorCode.UPSTREAM_REJECTED),
        (401, {"success": "False"}, UpstreamRejected, ErrorCode.UPSTREAM_DENIED),
        (403, {"success": "False"}, UpstreamRejected, ErrorCode.UPSTREAM_DENIED),
        (404, {"success": "False"}, UpstreamRejected, ErrorCode.UNSUPPORTED),
        (405, {"success": "False"}, UpstreamRejected, ErrorCode.UPSTREAM_REJECTED),
        (409, {"success": "False"}, UpstreamUncertain, ErrorCode.OUTCOME_UNKNOWN),
        (429, {"success": "False"}, UpstreamRejected, ErrorCode.RATE_LIMITED),
        (500, {"success": "True", "count": 1}, UpstreamUncertain, ErrorCode.OUTCOME_UNKNOWN),
        (302, {"success": "True", "count": 1}, UpstreamUncertain, ErrorCode.OUTCOME_UNKNOWN),
        (
            200,
            {"success": "False", "message": "upstream secret"},
            UpstreamRejected,
            ErrorCode.UPSTREAM_REJECTED,
        ),
        (200, {"success": "True", "count": 1}, UpstreamUncertain, ErrorCode.OUTCOME_UNKNOWN),
    ],
)
async def test_post_classification_and_single_attempt(
    status: int,
    payload: dict[str, Any],
    error: type[Exception],
    code: ErrorCode,
) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json=payload)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(error) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})
    assert calls == 1
    assert isinstance(caught.value, AppError)
    assert caught.value.code is code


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
async def test_no_httpx_request_is_reachable_through_write_error_chain() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadError("fake transport detail", request=request)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "once"})
    assert calls == 1
    pending: list[BaseException] = [caught.value]
    visited: set[int] = set()
    while pending:
        error = pending.pop()
        assert "fake-test-key" not in repr(error)
        assert "fake-test-key" not in str(error)
        request = getattr(error, "request", None)
        if request is not None:
            assert "fake-test-key" not in request.headers.values()
        if id(error) in visited:
            continue
        visited.add(id(error))
        if error.__cause__ is not None:
            pending.append(error.__cause__)
        if error.__context__ is not None:
            pending.append(error.__context__)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        httpx.RemoteProtocolError("fake"),
        httpx.WriteError("fake"),
        httpx.WriteTimeout("fake"),
        httpx.LocalProtocolError("fake"),
        RecursionError("fake"),
    ],
)
async def test_unexpected_post_failures_are_unknown_once(failure: Exception) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise failure

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "once"})
    assert calls == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        httpx.RemoteProtocolError("fake"),
        httpx.WriteError("fake"),
        httpx.WriteTimeout("fake"),
        httpx.LocalProtocolError("fake"),
    ],
)
async def test_unexpected_get_failures_are_retried_and_sanitized(failure: Exception) -> None:
    calls = 0
    delays: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise failure

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async with HttpxITFlowApi(
        settings(), transport=transport_for(handler), sleep=sleep, jitter=lambda _low, high: high
    ) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert calls == 4
    assert delays == [0.25, 0.5, 1]
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


@pytest.mark.anyio
async def test_certificate_verification_failure_is_not_retried() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        error = httpx.ConnectError("certificate verification failed", request=request)
        raise error from ssl.SSLCertVerificationError("certificate failed")

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert calls == 1
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert not caught.value.retryable


@pytest.mark.anyio
async def test_unserialisable_post_body_is_internal_and_never_sent() -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"success": True, "count": 1})

    recursive: list[Any] = []
    recursive.append(recursive)
    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"field": recursive})
    assert caught.value.code is ErrorCode.INTERNAL
    assert calls == 0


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
async def test_kb_article_create_parses_official_insert_id_response() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.method == "POST"
        assert request.url.path.endswith("/kb_articles/create.php")
        return httpx.Response(
            200, json={"success": "True", "count": "1", "data": [{"insert_id": "42"}]}
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        result = await api.write(
            WriteEndpoint.KB_ARTICLES_CREATE,
            {"kb_article_title": "Fake KB", "kb_article_markdown": "Fake text"},
        )
    assert (result.insert_id, result.count, calls) == (42, 1, 1)


@pytest.mark.anyio
@pytest.mark.parametrize("data", [None, [], [{"insert_id": None}], [{"insert_id": 0}]])
async def test_kb_article_create_without_valid_insert_id_stays_unknown(data: Any) -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        payload: dict[str, Any] = {"success": "True", "count": "1"}
        if data is not None:
            payload["data"] = data
        return httpx.Response(200, json=payload)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.KB_ARTICLES_CREATE, {"kb_article_title": "Fake KB"})
    assert calls == 1


@pytest.mark.anyio
async def test_missing_count_is_uncertain_for_update() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_UPDATE, {"project_id": 8})


@pytest.mark.anyio
@pytest.mark.parametrize("count", [-1, "-1", "\u0661", str(2**63)])
async def test_count_requires_bounded_ascii_nonnegative_integer(count: Any) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "count": count})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_UPDATE, {"project_id": 8})


@pytest.mark.anyio
async def test_write_excludes_key_fields_and_html_challenge_is_uncertain() -> None:
    seen_body: dict[str, Any] = {}
    secret = "fake-test-key"

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_body
        assert request.headers["Host"] == "flow.miautrix.tech"
        assert request.headers["Host"] == "flow.miautrix.tech"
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

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"success": True, "data": [{"client_id": i} for i in range(100)]},
        )

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.CLIENTS, max_items=1000)
    assert calls == 2
    assert caught.value.code is ErrorCode.CONFLICT
    assert not caught.value.retryable


@pytest.mark.anyio
async def test_get_retry_backoff_grows_and_is_bounded() -> None:
    calls = 0
    delays: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={})

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async with HttpxITFlowApi(
        settings(), transport=transport_for(handler), sleep=sleep, jitter=lambda _low, high: high
    ) as api:
        with pytest.raises(AppError):
            await api.read(ReadEndpoint.CLIENTS)
    assert calls == 4
    assert delays == [0.25, 0.5, 1]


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

    async with HttpxITFlowApi(
        configured_settings(itflow_timeout_seconds=3),
        transport=transport_for(handler),
        sleep=sleep,
    ) as api:
        assert await api.read(ReadEndpoint.CLIENTS) == []
    assert calls == 2
    assert delays == [10]


@pytest.mark.anyio
async def test_retry_after_that_exceeds_remaining_budget_is_not_slept() -> None:
    calls = 0
    delays: list[float] = []

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "10"}, json={})

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS)
    assert calls == 1
    assert delays == []
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert caught.value.retryable


@pytest.mark.anyio
@pytest.mark.parametrize("success", [{}, {"success": None}, {"success": 1}, {"success": "weird"}])
async def test_post_unknown_success_values_are_uncertain(success: dict[str, Any]) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**success, "count": 1})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_UPDATE, {"project_id": 1})


@pytest.mark.anyio
@pytest.mark.parametrize("status", [403, 429, 503, *range(520, 527)])
async def test_cloudflare_statuses_never_echo_body_or_retry_post(status: int) -> None:
    calls = 0
    body = "private upstream challenge text"

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text=body, headers={"content-type": "text/html"})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises((UpstreamRejected, UpstreamUncertain)) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "safe"})
    assert calls == 1
    assert body not in repr(caught.value)


@pytest.mark.anyio
@pytest.mark.parametrize("retry_after", ["nan", "-1"])
async def test_invalid_retry_after_uses_finite_jitter(retry_after: str) -> None:
    delays: list[float] = []
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": retry_after}, json={})
        return httpx.Response(200, json={"success": True, "data": []})

    async def sleep(delay: float) -> None:
        delays.append(delay)

    async with HttpxITFlowApi(
        settings(), transport=transport_for(handler), sleep=sleep, jitter=lambda low, high: high
    ) as api:
        assert await api.read(ReadEndpoint.CLIENTS) == []
    assert calls == 2
    assert delays == [0.25]


@pytest.mark.anyio
async def test_task_read_all_uses_one_request_and_max_items_and_short_pages_apply() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.url.path.endswith("tasks/read.php"):
            assert "limit" not in request.url.params
            assert "offset" not in request.url.params
            return httpx.Response(200, json={"success": True, "data": [{"task_id": 8}]})
        return httpx.Response(200, json={"success": True, "data": [{"client_id": calls}]})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        assert await api.read_all(ReadEndpoint.TASKS, {"ticket_id": 1}) == [{"task_id": 8}]
        assert await api.read_all(ReadEndpoint.CLIENTS, max_items=1) == [{"client_id": 2}]
    assert calls == 2

    async def too_many(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": True, "data": [{"client_id": 1}, {"client_id": 2}]},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(too_many), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.CLIENTS, max_items=1)
    assert caught.value.code is ErrorCode.PRECONDITION_FAILED


@pytest.mark.anyio
async def test_read_all_uses_limit_100_and_advances_by_page_length() -> None:
    offsets: list[str] = []
    limits: list[str] = []
    dataset = [{"client_id": index} for index in range(103)]

    async def handler(request: httpx.Request) -> httpx.Response:
        offsets.append(request.url.params["offset"])
        limits.append(request.url.params["limit"])
        start = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        return httpx.Response(
            200,
            json={"success": True, "data": dataset[start : start + limit]},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        rows = await api.read_all(ReadEndpoint.CLIENTS, max_items=110)
    assert len(rows) == 103
    assert offsets == ["0", "100"]
    assert limits == ["100", "100"]


@pytest.mark.anyio
async def test_shifted_pages_with_duplicate_primary_key_are_retryable_conflict() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        offset = request.url.params.get("offset")
        if offset == "0":
            rows = [{"client_id": i} for i in range(100)]
        else:
            rows = [{"client_id": 99}, *[{"client_id": i} for i in range(100, 199)]]
        return httpx.Response(200, json={"success": True, "data": rows})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.CLIENTS)
    assert caught.value.code is ErrorCode.CONFLICT
    assert caught.value.retryable


@pytest.mark.anyio
@pytest.mark.parametrize("insert_id", [8.7, True, 0, -1])
async def test_non_integer_insert_id_is_not_coerced_to_int(insert_id: Any) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"success": True, "count": "1", "data": [{"insert_id": insert_id}]},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})


@pytest.mark.anyio
async def test_transport_security_options_and_ca_are_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[str] = []
    context = ssl.create_default_context()
    monkeypatch.setattr(client_module.ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(context, "load_verify_locations", lambda *, cafile: loaded.append(cafile))
    api = HttpxITFlowApi(configured_settings(itflow_ca_file=Path("extra-ca.pem")))
    try:
        assert api._client.follow_redirects is False
        assert api._client._trust_env is False
        assert api._client.timeout.read == 1
        assert api._client._transport._pool._ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert loaded == ["extra-ca.pem"]
    finally:
        await api.aclose()


@pytest.mark.anyio
async def test_identity_encoding_response_cap_and_sanitized_traceback(caplog: Any) -> None:
    secret = "fake-test-key"
    query_secret = "upstream-private-text"
    encodings: list[str | None] = []
    api_key_params: list[str | None] = []
    caplog.set_level(logging.DEBUG)

    async def handler(request: httpx.Request) -> httpx.Response:
        encodings.append(request.headers.get("accept-encoding"))
        api_key_params.append(request.url.params.get("api_key"))
        return httpx.Response(
            200,
            json={"success": "False", "message": query_secret},
        )

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(AppError) as caught:
            await api.read(ReadEndpoint.CLIENTS, {"search": secret, "api_key": secret})
    rendered = "".join(traceback.format_exception(caught.value))
    records = "\n".join(record.getMessage() for record in caplog.records)
    assert encodings == ["identity"]
    assert api_key_params == [None]
    for forbidden in (secret, query_secret):
        assert forbidden not in rendered
        assert forbidden not in records

    async def large_handler(_: httpx.Request) -> httpx.Response:
        expanded = b"x" * (2 * 1024 * 1024 + 1)
        return httpx.Response(
            200,
            content=gzip.compress(expanded),
            headers={"content-encoding": "gzip"},
        )

    async with HttpxITFlowApi(
        settings(), transport=transport_for(large_handler), sleep=no_sleep
    ) as api:
        with pytest.raises(AppError, match="ITFlow answered with an error"):
            await api.read(ReadEndpoint.CLIENTS)


@pytest.mark.anyio
async def test_deep_json_context_and_full_traceback_do_not_leak(caplog: Any) -> None:
    secret = "UPSTREAM-BODY-SECRET"
    caplog.set_level(logging.DEBUG)
    content = (
        b'{"success":"True","count":1,"data":'
        + b"[" * 100000
        + f'"{secret}"'.encode()
        + b"]" * 100000
        + b"}"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "fake-test-key"
        return httpx.Response(200, content=content, headers={"content-type": "application/json"})

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain) as caught:
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "test"})
    context = caught.value.__context__
    rendered = "".join(traceback.format_exception(caught.value, chain=True))
    records = "\n".join(record.getMessage() for record in caplog.records)
    assert context is None
    assert secret not in rendered
    assert secret not in repr(context)
    assert secret not in records


@pytest.mark.anyio
@pytest.mark.parametrize("stall", [False, True])
async def test_loopback_post_drop_or_stall_is_uncertain_once(stall: bool) -> None:
    requests = 0
    received = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal requests
        requests += 1
        headers = await reader.readuntil(b"\r\n\r\n")
        length = 0
        for line in headers.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1].strip())
        if length:
            await reader.readexactly(length)
        received.set()
        if stall:
            await asyncio.sleep(1)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    fast_settings = configured_settings(
        itflow_base_url=f"http://127.0.0.1:{port}", itflow_timeout_seconds=0.05
    )
    try:
        async with HttpxITFlowApi(fast_settings) as api:
            with pytest.raises(UpstreamUncertain):
                await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "once"})
        assert received.is_set()
        assert requests == 1
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
async def test_post_dripping_faster_than_phase_timeout_stops_at_total_deadline_once() -> None:
    requests = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal requests
        requests += 1
        headers = await reader.readuntil(b"\r\n\r\n")
        length = next(
            int(line.split(b":", 1)[1].strip())
            for line in headers.split(b"\r\n")
            if line.lower().startswith(b"content-length:")
        )
        await reader.readexactly(length)
        body = b'{"success":true,"count":1}' + b" " * 100
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        try:
            for byte in body:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(0.06)
        except (ConnectionError, asyncio.CancelledError):
            pass
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    started = asyncio.get_running_loop().time()
    try:
        async with HttpxITFlowApi(
            configured_settings(
                itflow_base_url=f"http://127.0.0.1:{port}", itflow_timeout_seconds=0.1
            )
        ) as api:
            with pytest.raises(UpstreamUncertain):
                await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "once"})
        elapsed = asyncio.get_running_loop().time() - started
        assert elapsed < 0.8
        assert requests == 1
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
async def test_loopback_dropped_get_connection_retries() -> None:
    requests = 0

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal requests
        requests += 1
        await reader.readuntil(b"\r\n\r\n")
        if requests == 1:
            writer.close()
            await writer.wait_closed()
            return
        body = b'{"success":"True","data":[]}'
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with HttpxITFlowApi(
            configured_settings(
                itflow_base_url=f"http://127.0.0.1:{port}", itflow_timeout_seconds=1
            ),
            jitter=lambda _low, _high: 0,
            sleep=no_sleep,
        ) as api:
            assert await api.read(ReadEndpoint.CLIENTS) == []
        assert requests == 2
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
async def test_single_read_total_deadline_bounds_faster_than_phase_timeout_drip() -> None:
    body = b'{"success":"True","data":[]}' + b" " * 100

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        try:
            for byte in body:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(0.06)
        except ConnectionError:
            pass
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    started = asyncio.get_running_loop().time()
    try:
        async with HttpxITFlowApi(
            configured_settings(
                itflow_base_url=f"http://127.0.0.1:{port}", itflow_timeout_seconds=0.1
            )
        ) as api:
            with pytest.raises(AppError) as caught:
                await asyncio.wait_for(api.read(ReadEndpoint.CLIENTS), timeout=0.9)
        elapsed = asyncio.get_running_loop().time() - started
        assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
        assert caught.value.retryable
        assert elapsed < 0.7
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
async def test_read_all_has_one_overall_timeout_budget() -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.03)
        return httpx.Response(
            200,
            json={"success": True, "data": [{"client_id": calls * 100 + i} for i in range(100)]},
        )

    started = asyncio.get_running_loop().time()
    async with HttpxITFlowApi(
        configured_settings(itflow_timeout_seconds=0.05),
        transport=transport_for(handler),
        sleep=no_sleep,
    ) as api:
        with pytest.raises(AppError) as caught:
            await asyncio.wait_for(api.read_all(ReadEndpoint.CLIENTS, max_items=10000), timeout=1)
    elapsed = asyncio.get_running_loop().time() - started
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert caught.value.retryable
    assert elapsed < 0.9


@pytest.mark.anyio
async def test_read_all_fast_failures_stop_at_overall_retry_budget() -> None:
    calls = 0

    async def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    started = asyncio.get_running_loop().time()
    async with HttpxITFlowApi(
        configured_settings(itflow_timeout_seconds=0.1),
        transport=transport_for(handler),
        jitter=lambda _low, high: high,
    ) as api:
        with pytest.raises(AppError) as caught:
            await api.read_all(ReadEndpoint.CLIENTS, max_items=10000)
    elapsed = asyncio.get_running_loop().time() - started
    assert caught.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert calls == 3
    assert elapsed < 1.1


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["count", "insert_id"])
async def test_write_rejects_signed_64_bit_overflow(field: str) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        payload: dict[str, Any] = {"success": True, "count": 1}
        if field == "count":
            payload["count"] = 2**63
        else:
            payload["data"] = [{"insert_id": 2**63}]
        return httpx.Response(200, json=payload)

    async with HttpxITFlowApi(settings(), transport=transport_for(handler), sleep=no_sleep) as api:
        with pytest.raises(UpstreamUncertain):
            await api.write(WriteEndpoint.PROJECTS_CREATE, {"project_name": "safe"})
