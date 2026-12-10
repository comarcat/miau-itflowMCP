"""Async, bounded and deliberately conservative HTTP access to ITFlow."""

from __future__ import annotations

import asyncio
import json
import random
import ssl
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from .config import Settings
from .endpoints import ReadEndpoint, WriteEndpoint
from .errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from .ports import WriteResult

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_RETRIES = 3
_MAX_RETRY_AFTER = 10.0
_CREATIONS = frozenset(
    {
        WriteEndpoint.PROJECTS_CREATE,
        WriteEndpoint.TICKETS_CREATE,
        WriteEndpoint.TASKS_CREATE,
        WriteEndpoint.TICKET_REPLIES_CREATE,
        WriteEndpoint.TASK_APPROVALS_CREATE,
        WriteEndpoint.DOCUMENTS_CREATE,
    }
)
_DEFINITIVE_STATUS = {400, 401, 403, 404, 405}


class HttpxITFlowApi:
    """ITFlow API implementation with safe errors and no automatic POST replay."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._key = settings.itflow_api_key.reveal()
        self._base_url = f"{settings.itflow_base_url}/api/v1/"
        self._sleep = sleep
        self._jitter = jitter
        verify: ssl.SSLContext | bool = True
        if settings.itflow_ca_file is not None:
            verify = ssl.create_default_context()
            verify.load_verify_locations(cafile=str(settings.itflow_ca_file))
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"X-API-Key": self._key, "User-Agent": "Miautrix-ITFlow-MCP/1.0"},
            timeout=httpx.Timeout(settings.itflow_timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            verify=verify,
            transport=transport,
        )

    async def __aenter__(self) -> HttpxITFlowApi:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def read(
        self, endpoint: ReadEndpoint, params: Mapping[str, int | str] | None = None
    ) -> list[dict[str, Any]]:
        response = await self._get(endpoint, params or {})
        payload = self._decode(response)
        success = self._success(payload)
        data = payload.get("data")
        if not success:
            # read_output.php uses this exact message for no rows; offset>0 is
            # also its documented end-of-pagination signal.
            message = payload.get("message")
            if (
                message
                == "No resource (for this client and company) with the specified parameter(s)."
            ):
                return []
            raise self._read_failure(response)
        if data is None and endpoint is ReadEndpoint.TASKS:
            data = []
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow returned an invalid response.", True
            )
        return data

    async def read_all(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str] | None = None,
        *,
        max_items: int = 1000,
    ) -> list[dict[str, Any]]:
        if max_items < 0:
            raise AppError(ErrorCode.INVALID_INPUT, "max_items must not be negative.")
        base = dict(params or {})
        offset = int(base.get("offset", 0))
        result: list[dict[str, Any]] = []
        seen_pages: set[tuple[str, ...]] = set()
        while True:
            page = await self.read(endpoint, {**base, "limit": 100, "offset": offset})
            if len(result) + len(page) > max_items:
                raise AppError(
                    ErrorCode.PRECONDITION_FAILED, "The result exceeds the allowed limit."
                )
            if not page:
                return result
            # Repeated full pages indicate that the server ignored offset.
            fingerprint = tuple(json.dumps(row, sort_keys=True, default=str) for row in page)
            if fingerprint in seen_pages:
                raise AppError(
                    ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow pagination did not advance.", True
                )
            seen_pages.add(fingerprint)
            result.extend(page)
            if len(page) < 100:
                return result
            offset += len(page)

    async def write(self, endpoint: WriteEndpoint, body: Mapping[str, Any]) -> WriteResult:
        try:
            safe_body = {key: value for key, value in body.items() if key.lower() != "api_key"}
            response = await self._send_bounded("POST", endpoint.value, json=safe_body)
        except AppError:
            raise UpstreamUncertain() from None
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise UpstreamRejected(retryable=True) from None
        except httpx.HTTPError:
            raise UpstreamUncertain() from None
        if response.status_code in _DEFINITIVE_STATUS:
            raise UpstreamRejected()
        if response.status_code == 429:
            raise UpstreamRejected(ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True)
        if response.status_code < 200 or response.status_code >= 300:
            raise UpstreamUncertain()
        try:
            payload = self._json(response)
        except (ValueError, json.JSONDecodeError):
            raise UpstreamUncertain() from None
        if not self._success(payload):
            raise UpstreamRejected()
        count = self._integer(payload.get("count"))
        if count is None:
            raise UpstreamUncertain()
        insert_id: int | None = None
        if endpoint in _CREATIONS:
            data = payload.get("data")
            if isinstance(data, list) and data and isinstance(data[0], dict):
                insert_id = self._integer(data[0].get("insert_id"))
            if insert_id is None or insert_id <= 0:
                raise UpstreamUncertain()
        return WriteResult(insert_id=insert_id, count=count, extra=payload)

    async def _get(self, endpoint: ReadEndpoint, params: Mapping[str, int | str]) -> httpx.Response:
        for attempt in range(_MAX_RETRIES + 1):
            try:
                response = await self._send_bounded("GET", endpoint.value, params=params)
            except (
                httpx.ConnectError,
                httpx.ConnectTimeout,
                httpx.ReadTimeout,
                httpx.ReadError,
                httpx.PoolTimeout,
            ):
                if attempt >= _MAX_RETRIES:
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True
                    ) from None
                await self._sleep(self._jitter(0, min(0.25 * (2**attempt), 2.0)))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt >= _MAX_RETRIES:
                    if response.status_code == 429:
                        raise AppError(
                            ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True
                        )
                    raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True)
                retry_after = self._retry_after(response)
                delay = (
                    retry_after
                    if retry_after is not None
                    else self._jitter(0, min(0.25 * 2**attempt, 2.0))
                )
                await self._sleep(delay)
                continue
            return response
        raise AssertionError("unreachable")

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("Retry-After")
        try:
            value = float(raw) if raw is not None else None
        except ValueError:
            return None
        return min(max(value, 0.0), _MAX_RETRY_AFTER) if value is not None else None

    async def _send_bounded(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        request = self._client.build_request(method, path, **kwargs)
        response = await self._client.send(request, stream=True)
        chunks: list[bytes] = []
        size = 0
        try:
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > _MAX_RESPONSE_BYTES:
                    await response.aclose()
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "ITFlow returned an oversized response.",
                        True,
                    )
                chunks.append(chunk)
        except BaseException:
            await response.aclose()
            raise
        response._content = b"".join(chunks)
        await response.aclose()
        return response

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        # Cloudflare challenge and proxy errors are HTML regardless of status.
        content_type = response.headers.get("content-type", "").lower()
        if "text/html" in content_type or response.content.lstrip().startswith(
            (b"<!DOCTYPE html", b"<html")
        ):
            raise ValueError
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError
        return value

    def _decode(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code in _DEFINITIVE_STATUS:
            raise self._read_failure(response)
        if response.status_code == 429:
            raise AppError(ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True)
        if response.status_code < 200 or response.status_code >= 300:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True)
        try:
            return self._json(response)
        except (ValueError, json.JSONDecodeError):
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow returned an invalid response.", True
            ) from None

    @staticmethod
    def _success(payload: Mapping[str, Any]) -> bool:
        value = payload.get("success")
        return value is True or (isinstance(value, str) and value.lower() == "true")

    @staticmethod
    def _integer(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _read_failure(response: httpx.Response) -> AppError:
        return AppError(ErrorCode.UPSTREAM_REJECTED, "ITFlow rejected the read request.")
