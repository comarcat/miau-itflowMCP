"""Async, bounded and deliberately conservative HTTP access to ITFlow."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import ssl
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, cast

import httpx

from .config import Secret, Settings
from .endpoints import ReadEndpoint, WriteEndpoint
from .errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from .ports import WriteResult

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_DOCUMENT_LIST_BYTES = 8 * 1024 * 1024
_MAX_RETRIES = 3
_MAX_RETRY_AFTER = 10.0
# One attempt is bounded to four times the configured per-phase timeout. This
# allows normal DNS/connect/TLS/read phases while bounding slow-drip responses.
_TOTAL_TIMEOUT_FACTOR = 4.0
_READ_ALL_TIMEOUT_FACTOR = 12.0
_MAX_INTEGER = 2**63 - 1
_REQUEST_SLOTS = threading.BoundedSemaphore(4)
_COULD_NOT_REACH_ITFLOW = "Could not reach ITFlow."
_ITFLOW_ANSWERED_WITH_ERROR = "ITFlow answered with an error."
_LOG = logging.getLogger("httpx")
_LOG.setLevel(logging.WARNING)
_CREATIONS = frozenset(
    {
        WriteEndpoint.PROJECTS_CREATE,
        WriteEndpoint.TICKETS_CREATE,
        WriteEndpoint.TASKS_CREATE,
        WriteEndpoint.TICKET_REPLIES_CREATE,
        WriteEndpoint.TASK_APPROVALS_CREATE,
        WriteEndpoint.DOCUMENTS_CREATE,
        WriteEndpoint.CREDENTIALS_CREATE,
        WriteEndpoint.KB_ARTICLES_CREATE,
    }
)
_DEFINITIVE_STATUS = {400, 401, 403, 404, 405}


async def _acquire_request_slot(deadline: float) -> None:
    """Acquire a process-wide slot without blocking an event loop or worker thread."""
    while not _REQUEST_SLOTS.acquire(blocking=False):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        await asyncio.sleep(min(0.01, remaining))


class _CountingByteStream(httpx.AsyncByteStream):
    """Count transport bytes before content decoding can buffer or discard them."""

    def __init__(self, stream: httpx.AsyncByteStream, counter: list[int], limit: int) -> None:
        self._stream = stream
        self._counter = counter
        self._limit = limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            self._counter[0] += len(chunk)
            if self._counter[0] > self._limit:
                raise AppError(
                    ErrorCode.PRECONDITION_FAILED,
                    "The document listing reached its response-size limit; narrow the search or "
                    "read one document.",
                )
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class HttpxITFlowApi:
    """ITFlow API implementation with safe errors and no automatic POST replay."""

    def __init__(
        self,
        settings: Settings,
        *,
        api_key: str | None = None,
        decrypt_password: Secret | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._key = settings.itflow_api_key.reveal() if api_key is None else api_key
        self._decrypt_password = decrypt_password.reveal() if decrypt_password else None
        self._base_url = f"{settings.itflow_base_url}/api/v1/"
        self._sleep = sleep
        self._jitter = jitter
        self._total_timeout = settings.itflow_timeout_seconds * _TOTAL_TIMEOUT_FACTOR
        self._read_all_timeout = settings.itflow_timeout_seconds * _READ_ALL_TIMEOUT_FACTOR
        verify: ssl.SSLContext | bool = True
        if settings.itflow_ca_file is not None:
            verify = ssl.create_default_context()
            verify.load_verify_locations(cafile=str(settings.itflow_ca_file))
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={
                "X-API-Key": self._key,
                **({"Host": settings.itflow_host_header} if settings.itflow_host_header else {}),
                "User-Agent": "Miautrix-ITFlow-MCP/1.0",
                "Accept-Encoding": "identity",
            },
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
        if endpoint is ReadEndpoint.CREDENTIALS and self._decrypt_password is None:
            raise AppError(ErrorCode.UNSUPPORTED, "Credentials are not configured.")
        timed_out = False
        failed = False
        try:
            deadline = asyncio.get_running_loop().time() + self._total_timeout
            async with asyncio.timeout_at(deadline):
                return await self._read_page(endpoint, params or {}, deadline)
        except TimeoutError:
            timed_out = True
        except AppError:
            raise
        except Exception:
            failed = True
        if timed_out:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _COULD_NOT_REACH_ITFLOW, True)
        if failed:
            raise AppError(ErrorCode.INTERNAL, "The read could not be completed.")
        raise AssertionError("unreachable")

    async def read_all(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str] | None = None,
        *,
        max_items: int = 1000,
    ) -> list[dict[str, Any]]:
        if endpoint is ReadEndpoint.CREDENTIALS and self._decrypt_password is None:
            raise AppError(ErrorCode.UNSUPPORTED, "Credentials are not configured.")
        timed_out = False
        failed = False
        try:
            if max_items < 0:
                raise AppError(ErrorCode.INVALID_INPUT, "max_items must not be negative.")
            base = dict(params or {})
            deadline = asyncio.get_running_loop().time() + self._read_all_timeout
            async with asyncio.timeout_at(deadline):
                if endpoint is ReadEndpoint.TASKS:
                    page = await self._read_page(endpoint, base, deadline)
                    if len(page) > max_items:
                        raise AppError(
                            ErrorCode.PRECONDITION_FAILED,
                            "The result exceeds the allowed limit.",
                        )
                    return page
                offset = int(base.get("offset", 0))
                result: list[dict[str, Any]] = []
                seen_ids: set[int] = set()
                seen_pages: set[tuple[str, ...]] = set()
                document_bytes = [0] if endpoint is ReadEndpoint.DOCUMENTS else None
                id_field = _PRIMARY_KEYS[endpoint]
                while True:
                    page = await self._read_page(
                        endpoint,
                        {**base, "limit": 100, "offset": offset},
                        deadline,
                        document_bytes,
                    )
                    if len(result) + len(page) > max_items:
                        raise AppError(
                            ErrorCode.PRECONDITION_FAILED,
                            "The result exceeds the allowed limit.",
                        )
                    if not page:
                        return result
                    fingerprint = tuple(
                        json.dumps(row, sort_keys=True, default=str) for row in page
                    )
                    if fingerprint in seen_pages:
                        raise AppError(
                            ErrorCode.CONFLICT,
                            "ITFlow ignored the pagination offset.",
                            False,
                        )
                    seen_pages.add(fingerprint)
                    ids = [self._integer(row.get(id_field)) for row in page]
                    if all(item is not None for item in ids):
                        if any(item in seen_ids for item in ids):
                            raise AppError(
                                ErrorCode.CONFLICT,
                                "The listing changed during pagination; retry the read.",
                                True,
                            )
                        seen_ids.update(item for item in ids if item is not None)
                    result.extend(page)
                    if len(page) < 100:
                        return result
                    offset += len(page)
        except TimeoutError:
            timed_out = True
        except AppError:
            raise
        except Exception:
            failed = True
        if timed_out:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _COULD_NOT_REACH_ITFLOW, True)
        if failed:
            raise AppError(ErrorCode.INTERNAL, "The read could not be completed.")
        raise AssertionError("unreachable")

    async def write(self, endpoint: WriteEndpoint, body: Mapping[str, Any]) -> WriteResult:
        if endpoint in {WriteEndpoint.CREDENTIALS_CREATE, WriteEndpoint.CREDENTIALS_UPDATE} and (
            self._decrypt_password is None
        ):
            raise AppError(ErrorCode.UNSUPPORTED, "Credentials are not configured.")
        invalid = False
        try:
            safe_body = {
                key: value
                for key, value in body.items()
                if key.lower() not in {"api_key", "api_key_decrypt_password"}
            }
            if endpoint in {WriteEndpoint.CREDENTIALS_CREATE, WriteEndpoint.CREDENTIALS_UPDATE}:
                safe_body["api_key_decrypt_password"] = self._decrypt_password
            request = self._client.build_request("POST", endpoint.value, json=safe_body)
        except Exception:
            invalid = True
        if invalid:
            raise AppError(ErrorCode.INTERNAL, "The write request is invalid.")
        failure: str | None = None
        deadline = asyncio.get_running_loop().time() + self._total_timeout
        acquired = False
        try:
            await _acquire_request_slot(deadline)
            acquired = True
        except TimeoutError:
            # No slot means no request was sent, so this is a definitive rejection.
            raise UpstreamRejected(
                ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is busy.", True
            ) from None
        try:
            response = await self._send_bounded(request, deadline)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            failure = "connect"
        except AppError:
            failure = "uncertain"
        except Exception:
            failure = "uncertain"
        finally:
            if acquired:
                _REQUEST_SLOTS.release()
        if failure == "connect":
            raise UpstreamRejected(retryable=True)
        if failure is not None:
            raise UpstreamUncertain()
        if response.status_code in _DEFINITIVE_STATUS:
            if response.status_code == 401 or response.status_code == 403:
                raise UpstreamRejected(ErrorCode.UPSTREAM_DENIED, self._denied_message(response))
            if response.status_code == 404:
                raise UpstreamRejected(
                    ErrorCode.UNSUPPORTED, "ITFlow does not support this endpoint."
                )
            raise UpstreamRejected()
        if response.status_code == 429:
            raise UpstreamRejected(ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True)
        if response.status_code < 200 or response.status_code >= 300:
            raise UpstreamUncertain()
        decode_failed = False
        payload: dict[str, Any] = {}
        try:
            payload = self._json(response)
        except Exception:
            decode_failed = True
        if decode_failed:
            raise UpstreamUncertain()
        success_value = payload.get("success")
        if self._is_false(success_value):
            raise UpstreamRejected()
        if not (
            success_value is True
            or (isinstance(success_value, str) and success_value.lower() == "true")
        ):
            raise UpstreamUncertain()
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

    async def _get_until(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str],
        deadline: float,
        byte_counter: list[int] | None = None,
    ) -> httpx.Response:
        for attempt in range(_MAX_RETRIES + 1):
            failure = False
            certificate_error = False
            decoding_error = False
            try:
                request_deadline = min(
                    deadline, asyncio.get_running_loop().time() + self._total_timeout
                )
                safe_params = {
                    key: value
                    for key, value in params.items()
                    if key.lower() not in {"api_key", "api_key_decrypt_password"}
                }
                get_body = (
                    {"api_key_decrypt_password": self._decrypt_password}
                    if endpoint is ReadEndpoint.CREDENTIALS and self._decrypt_password is not None
                    else None
                )
                request = self._client.build_request(
                    "GET", endpoint.value, params=safe_params, json=get_body
                )
                await _acquire_request_slot(request_deadline)
                try:
                    document_budget = (
                        _MAX_DOCUMENT_LIST_BYTES - byte_counter[0]
                        if byte_counter is not None
                        else None
                    )
                    if document_budget is not None and document_budget <= 0:
                        raise AppError(
                            ErrorCode.PRECONDITION_FAILED,
                            "The document listing reached its response-size limit; narrow the "
                            "search or read one document.",
                        )
                    response = await self._send_bounded(
                        request,
                        request_deadline,
                        max_bytes=document_budget,
                        byte_counter=byte_counter,
                    )
                finally:
                    _REQUEST_SLOTS.release()
            except AppError:
                raise
            except httpx.DecodingError:
                decoding_error = True
            except Exception as exc:
                failure = True
                certificate_error = self._has_certificate_error(exc)
            if decoding_error:
                # Raise after leaving the exception handler so the HTTPX error,
                # including its request and credential headers, is not chained.
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True)
            if certificate_error:
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _COULD_NOT_REACH_ITFLOW)
            if failure:
                if attempt >= _MAX_RETRIES:
                    raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _COULD_NOT_REACH_ITFLOW, True)
                delay = self._jitter(0, min(0.25 * (2**attempt), 2.0))
                await self._sleep_for_retry(delay, deadline, _COULD_NOT_REACH_ITFLOW)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt >= _MAX_RETRIES:
                    if response.status_code == 429:
                        raise AppError(
                            ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True
                        )
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True
                    )
                retry_after = self._retry_after(response)
                delay = (
                    retry_after
                    if retry_after is not None
                    else self._jitter(0, min(0.25 * 2**attempt, 2.0))
                )
                await self._sleep_for_retry(delay, deadline, _ITFLOW_ANSWERED_WITH_ERROR)
                continue
            return response
        raise AssertionError("unreachable")

    async def _read_page(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str],
        deadline: float,
        byte_counter: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        response = await self._get_until(endpoint, params, deadline, byte_counter)
        payload = self._decode(response)
        success = payload.get("success")
        if self._is_false(success):
            message = payload.get("message")
            if (
                message
                == "No resource (for this client and company) with the specified parameter(s)."
            ):
                return []
            raise self._read_failure(response)
        if not self._is_true(success):
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True)
        data = payload.get("data")
        if data is None and endpoint is ReadEndpoint.TASKS:
            data = []
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True)
        return data

    def _sleep_if_fits(self, delay: float, deadline: float, message: str) -> None:
        remaining = deadline - asyncio.get_running_loop().time()
        if not math.isfinite(delay) or delay < 0 or delay >= remaining:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, message, True)

    async def _sleep_for_retry(self, delay: float, deadline: float, message: str) -> None:
        self._sleep_if_fits(delay, deadline, message)
        await self._sleep(delay)

    @staticmethod
    def _has_certificate_error(error: BaseException) -> bool:
        pending = [error]
        visited: set[int] = set()
        while pending:
            current = pending.pop()
            if id(current) in visited:
                continue
            visited.add(id(current))
            if isinstance(current, ssl.SSLCertVerificationError):
                return True
            if current.__cause__ is not None:
                pending.append(current.__cause__)
            if current.__context__ is not None:
                pending.append(current.__context__)
        return False

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        raw = response.headers.get("Retry-After")
        try:
            value = float(raw) if raw is not None else None
        except ValueError:
            return None
        return (
            min(value, _MAX_RETRY_AFTER)
            if value is not None and math.isfinite(value) and value >= 0
            else None
        )

    async def _send_bounded(
        self,
        request: httpx.Request,
        deadline: float | None = None,
        *,
        max_bytes: int | None = None,
        byte_counter: list[int] | None = None,
    ) -> httpx.Response:
        end = (
            deadline
            if deadline is not None
            else asyncio.get_running_loop().time() + self._total_timeout
        )
        async with asyncio.timeout_at(end):
            response = await self._client.send(request, stream=True)
            return await self._read_bounded_response(
                response, max_bytes=max_bytes, byte_counter=byte_counter
            )

    async def _read_bounded_response(
        self,
        response: httpx.Response,
        *,
        max_bytes: int | None = None,
        byte_counter: list[int] | None = None,
    ) -> httpx.Response:
        chunks: list[bytes] = []
        size = 0
        response_limit = (
            _MAX_RESPONSE_BYTES if max_bytes is None else min(_MAX_RESPONSE_BYTES, max_bytes)
        )
        if byte_counter is not None:
            # Enforce the listing cap at the transport boundary, before HTTPX buffers bytes.
            response.stream = _CountingByteStream(
                cast(httpx.AsyncByteStream, response.stream),
                byte_counter,
                _MAX_DOCUMENT_LIST_BYTES,
            )
        try:
            async for chunk in response.aiter_bytes(chunk_size=min(64 * 1024, response_limit)):
                size += len(chunk)
                if size > response_limit:
                    await response.aclose()
                    if max_bytes is not None and max_bytes <= _MAX_RESPONSE_BYTES:
                        raise AppError(
                            ErrorCode.PRECONDITION_FAILED,
                            "The document listing reached its response-size limit; narrow the "
                            "search or read one document.",
                        )
                    raise AppError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        _ITFLOW_ANSWERED_WITH_ERROR,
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
        if response.status_code in {401, 403}:
            raise AppError(ErrorCode.UPSTREAM_DENIED, self._denied_message(response))
        if response.status_code == 404:
            raise AppError(ErrorCode.UNSUPPORTED, "ITFlow does not support this endpoint.")
        if response.status_code in {400, 405}:
            raise self._read_failure(response)
        if response.status_code == 429:
            raise AppError(ErrorCode.RATE_LIMITED, "ITFlow rate limited the request.", True)
        if response.status_code < 200 or response.status_code >= 300:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True)
        invalid = False
        payload: dict[str, Any] = {}
        try:
            payload = self._json(response)
        except Exception:
            invalid = True
        if invalid:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, _ITFLOW_ANSWERED_WITH_ERROR, True)
        return payload

    def _denied_message(self, response: httpx.Response) -> str:
        """Classify a 401/403 by safe response shape without exposing its body."""
        from_itflow = False
        try:
            payload = self._json(response)
            from_itflow = "success" in payload and (
                self._is_true(payload["success"]) or self._is_false(payload["success"])
            )
        except (TypeError, ValueError):
            from_itflow = False
        return (
            "ITFlow refused the request." if from_itflow else "An intermediary refused the request."
        )

    @staticmethod
    def _is_true(value: Any) -> bool:
        return value is True or (isinstance(value, str) and value.lower() == "true")

    @staticmethod
    def _is_false(value: Any) -> bool:
        return value is False or (isinstance(value, str) and value.lower() == "false")

    @staticmethod
    def _integer(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if 0 <= value <= _MAX_INTEGER else None
        if (
            isinstance(value, str)
            and 0 < len(value) <= 19
            and value.isascii()
            and value.isdecimal()
        ):
            try:
                parsed = int(value)
            except ValueError:
                return None
            return parsed if parsed <= _MAX_INTEGER else None
        return None

    @staticmethod
    def _read_failure(response: httpx.Response) -> AppError:
        return AppError(ErrorCode.UPSTREAM_REJECTED, "ITFlow rejected the read request.")


_PRIMARY_KEYS = {
    ReadEndpoint.CLIENTS: "client_id",
    ReadEndpoint.PROJECTS: "project_id",
    ReadEndpoint.TICKETS: "ticket_id",
    ReadEndpoint.TASKS: "task_id",
    ReadEndpoint.TICKET_REPLIES: "ticket_reply_id",
    ReadEndpoint.DOCUMENTS: "document_id",
    ReadEndpoint.CREDENTIALS: "credential_id",
    ReadEndpoint.CONTACTS: "contact_id",
    ReadEndpoint.ASSETS: "asset_id",
    ReadEndpoint.SOFTWARE: "software_id",
    ReadEndpoint.KB_ARTICLES: "kb_article_id",
    ReadEndpoint.CATEGORIES: "category_id",
}
"""The id column each read endpoint paginates on, used by ``read_all`` to detect a page
it has already seen. **Every** member of ``ReadEndpoint`` must appear here: a missing
entry raises KeyError inside a generic ``except Exception`` and surfaces as an opaque
internal error, which is how ERR-067 cost an afternoon. A contract test enforces it."""
