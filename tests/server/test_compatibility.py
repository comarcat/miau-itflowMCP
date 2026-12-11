from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import pytest

from miautrix_itflow_mcp.compatibility import C15Runner
from miautrix_itflow_mcp.endpoints import ReadEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Identity, Role, Scope, ToolName, ToolResult
from miautrix_itflow_mcp.ports import Plan, ReadOutcome, VerifiedEntity


class _Api:
    def __init__(self, *, delay: bool = False) -> None:
        self.calls: list[tuple[ReadEndpoint, Mapping[str, int | str] | None]] = []
        self.failures: dict[ReadEndpoint, list[ErrorCode]] = {}
        self.delay = delay

    async def read(self, endpoint: ReadEndpoint, params=None):
        self.calls.append((endpoint, params))
        if self.delay:
            await asyncio.sleep(0)
        failures = self.failures.get(endpoint, [])
        if failures:
            code = failures.pop(0)
            raise AppError(code, "Safe fake error.")
        return []


class _Runner:
    def __init__(self) -> None:
        self.mutations = 0
        self.reads = 0

    async def read(self, _tool: ToolName, _call) -> ToolResult:
        self.reads += 1
        return ToolResult(ok=True, entity_type="test", data={})

    async def mutate(
        self,
        _tool: ToolName,
        operation_id: str,
        _payload: Mapping[str, object],
        prepare: Callable[[Identity, str], Awaitable[Plan]],
    ) -> ToolResult:
        self.mutations += 1
        try:
            await prepare(Identity("reader", Role.READER, frozenset({0})), "ref")
        except AppError as exc:
            return ToolResult.failure(exc, operation_id)
        return ToolResult(ok=True, operation_id=operation_id, entity_type="test", data={})

    async def shutdown(self) -> None:
        return None


def _plan() -> Plan:
    return Plan(
        entity_type="project",
        scope=Scope(client_id=0),
        steps=(),
        already_satisfied=VerifiedEntity(1, {}),
    )


@pytest.mark.anyio
async def test_c15_success_is_cached_and_reads_are_not_blocked() -> None:
    api, operation_runner = _Api(), _Runner()
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]

    read_result = await runner.read(ToolName.ITFLOW_HEALTH, _unused_read)
    assert read_result.ok is True
    assert api.calls == []

    for op_id in ("first", "second"):
        result = await runner.mutate(ToolName.CREATE_PROJECT, op_id, {}, _prepare)
        assert result.ok is True
    assert api.calls == [
        (ReadEndpoint.PROJECTS, {"limit": 1}),
        (ReadEndpoint.TASKS, {"task_id": 1}),
    ]
    assert operation_runner.mutations == 2


@pytest.mark.anyio
async def test_c15_missing_endpoint_blocks_mutations_but_reprobes() -> None:
    api, operation_runner = _Api(), _Runner()
    api.failures[ReadEndpoint.TASKS] = [ErrorCode.UNSUPPORTED, ErrorCode.UNSUPPORTED]
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]

    for op_id in ("first", "second"):
        result = await runner.mutate(ToolName.CREATE_PROJECT, op_id, {}, _prepare)
        assert result.ok is False
        assert result.error is not None and result.error.code == ErrorCode.UNSUPPORTED.value
    assert operation_runner.mutations == 2
    assert [endpoint for endpoint, _ in api.calls] == [
        ReadEndpoint.PROJECTS,
        ReadEndpoint.TASKS,
        ReadEndpoint.PROJECTS,
        ReadEndpoint.TASKS,
    ]


@pytest.mark.anyio
async def test_c15_transient_probe_failure_is_not_cached() -> None:
    api, operation_runner = _Api(), _Runner()
    api.failures[ReadEndpoint.PROJECTS] = [ErrorCode.UPSTREAM_DENIED]
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]

    refused = await runner.mutate(ToolName.CREATE_PROJECT, "first", {}, _prepare)
    assert refused.error is not None and refused.error.code == ErrorCode.UPSTREAM_DENIED.value
    success = await runner.mutate(ToolName.CREATE_PROJECT, "second", {}, _prepare)
    assert success.ok is True
    assert len(api.calls) == 4


@pytest.mark.anyio
async def test_concurrent_first_mutations_share_the_c15_probe_pair() -> None:
    api, operation_runner = _Api(delay=True), _Runner()
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]

    results = await asyncio.gather(
        *(
            runner.mutate(ToolName.CREATE_PROJECT, f"first-{index}", {}, _prepare)
            for index in range(8)
        )
    )

    assert all(result.ok for result in results)
    assert len(api.calls) == 2
    assert operation_runner.mutations == 8


async def _unused_read(_identity: Identity) -> ReadOutcome:
    return ReadOutcome.unscoped("health", {})


async def _prepare(_identity: Identity, _ref: str) -> Plan:
    return _plan()
