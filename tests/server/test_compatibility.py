from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping

import pytest

import miautrix_itflow_mcp.compatibility as compatibility_module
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
        self.compatibility_cache_key: object = "process"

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
async def test_c15_support_cache_is_scoped_to_identity_and_generation() -> None:
    api, operation_runner = _Api(), _Runner()
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]

    assert (await runner.mutate(ToolName.CREATE_PROJECT, "first", {}, _prepare)).ok
    api.compatibility_cache_key = ("agent-b", 0)
    assert (await runner.mutate(ToolName.CREATE_PROJECT, "second", {}, _prepare)).ok
    api.compatibility_cache_key = ("reader", 1)
    assert (await runner.mutate(ToolName.CREATE_PROJECT, "third", {}, _prepare)).ok
    assert len(api.calls) == 6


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


@pytest.mark.anyio
async def test_c15_probe_timeout_is_bounded_and_retried_before_mutation(monkeypatch) -> None:
    monkeypatch.setattr(compatibility_module, "_C15_PROBE_TIMEOUT_SECONDS", 0.02)

    class TimeoutOnceApi(_Api):
        def __init__(self) -> None:
            super().__init__()
            self.timeout = True

        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, params))
            if self.timeout:
                self.timeout = False
                await asyncio.Event().wait()
            return []

    api, operation_runner = TimeoutOnceApi(), _Runner()
    runner = C15Runner(operation_runner, api)  # type: ignore[arg-type]
    started = asyncio.get_running_loop().time()
    first = await runner.mutate(ToolName.CREATE_PROJECT, "first-timeout", {}, _prepare)
    elapsed = asyncio.get_running_loop().time() - started

    assert first.error is not None
    assert first.error.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert first.error.retryable is True
    assert elapsed < 0.2
    assert operation_runner.mutations == 1

    second = await runner.mutate(ToolName.CREATE_PROJECT, "second-attempt", {}, _prepare)
    assert second.ok is True
    assert operation_runner.mutations == 2
    assert len(api.calls) == 3  # timed out projects probe, then both probes on retry


@pytest.mark.anyio
async def test_c15_delegates_audit_refusal_to_the_wrapped_runner() -> None:
    """ERR-051: the wrapper shipped without this and every refusal went unaudited.

    The tool wrapper calls ``audit_refusal`` for each refusal it decides itself.
    ``C15Runner`` wraps the real runner in every deployment, so a missing method
    there meant a read-only or forbidden attempt raised ``AttributeError``, reached
    the client as an opaque "Error executing tool X", and left no audit row.
    """
    recorded: list[tuple[str | None, ToolName, ErrorCode]] = []

    class RecordingRunner(_Runner):
        async def audit_refusal(self, identity, tool, error, started) -> bool:
            recorded.append((identity.name if identity else None, tool, error.code))
            return True

    inner = RecordingRunner()
    runner = C15Runner(inner, _Api())
    stored = await runner.audit_refusal(
        Identity("someone", Role.READER, frozenset({0})),
        ToolName.CREATE_PROJECT,
        AppError(ErrorCode.FORBIDDEN, "This operation is not permitted."),
        0.0,
    )
    assert stored is True
    assert recorded == [("someone", ToolName.CREATE_PROJECT, ErrorCode.FORBIDDEN)]


def test_c15_probe_timeout_is_shorter_than_the_tool_budget() -> None:
    assert compatibility_module._C15_PROBE_TIMEOUT_SECONDS == 2.0


async def _unused_read(_identity: Identity) -> ReadOutcome:
    return ReadOutcome.unscoped("health", {})


async def _prepare(_identity: Identity, _ref: str) -> Plan:
    return _plan()
