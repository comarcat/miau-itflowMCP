"""Runtime guards for ITFlow versions with incomplete read endpoint coverage."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .endpoints import ReadEndpoint
from .errors import AppError, ErrorCode
from .models import Identity, ToolName, ToolResult
from .ports import ITFlowApi, Plan, ReadOutcome
from .runner import OperationRunner

_C15_PROBE_TIMEOUT_SECONDS = 2.0


class C15Runner:
    """Block writes unless both ITFlow 26.12 read endpoints have answered once.

    The first mutation performs read-only probes for projects and tasks. Reads are
    delegated directly. A successful pair is cached for this process; any failure is
    retried before the next mutation, and a missing endpoint returns ``unsupported``.
    """

    def __init__(self, runner: OperationRunner, api: ITFlowApi) -> None:
        self._runner = runner
        self._api = api
        self._probe_lock = asyncio.Lock()
        self._supported: set[object] = set()

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        return await self._runner.read(tool, call)

    async def mutate(
        self,
        tool: ToolName,
        operation_id: str,
        payload: Mapping[str, Any],
        prepare: Callable[[Identity, str], Awaitable[Plan]],
    ) -> ToolResult:
        async def prepare_after_check(identity: Identity, ref: str) -> Plan:
            error = await self._check_support()
            if error is not None:
                raise error
            return await prepare(identity, ref)

        return await self._runner.mutate(tool, operation_id, payload, prepare_after_check)

    async def audit_refusal(
        self, identity: Identity | None, tool: ToolName, error: AppError, started: float
    ) -> bool:
        return await self._runner.audit_refusal(identity, tool, error, started)

    async def shutdown(self) -> None:
        await self._runner.shutdown()

    async def _check_support(self) -> AppError | None:
        cache_key = getattr(self._api, "compatibility_cache_key", "process")
        if cache_key in self._supported:
            return None
        async with self._probe_lock:
            if cache_key in self._supported:
                return None
            missing = False
            failure: AppError | None = None
            probes = (
                (ReadEndpoint.PROJECTS, {"limit": 1}),
                (ReadEndpoint.TASKS, {"task_id": 1}),
            )
            try:
                async with asyncio.timeout(_C15_PROBE_TIMEOUT_SECONDS):
                    for endpoint, params in probes:
                        try:
                            await self._api.read(endpoint, params)
                        except AppError as exc:
                            if exc.code is ErrorCode.UNSUPPORTED:
                                missing = True
                            elif failure is None:
                                failure = exc
            except TimeoutError:
                return AppError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "The ITFlow compatibility check timed out.",
                    True,
                )
            if missing:
                return AppError(
                    ErrorCode.UNSUPPORTED,
                    "This ITFlow does not provide all required 26.12 read endpoints.",
                )
            if failure is not None:
                return failure
            self._supported.add(cache_key)
            return None
