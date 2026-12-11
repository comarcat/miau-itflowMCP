"""Architecture section 5 and 6 assertions shared by feature tool tests."""

from __future__ import annotations

import asyncio
import secrets
from copy import deepcopy
from dataclasses import replace
from typing import Any

import httpx
from starlette.responses import JSONResponse
from starlette.routing import request_response

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Role

from . import MutationCase, ReadCase, ToolKit


def _posts(kit: ToolKit) -> list[dict[str, Any]]:
    return [entry for entry in kit.fake.requests if entry.get("method") == "POST"]


def _args(case: MutationCase, **overrides: Any) -> dict[str, Any]:
    args = deepcopy(case.arguments)
    args.update(overrides)
    return args


def _nth(case: MutationCase, endpoint: str, step_index: int) -> int:
    endpoints = case.step_endpoints or (endpoint,)
    selected = endpoints[step_index]
    return 1 + sum(item == selected for item in endpoints[:step_index])


async def forbidden_roles(kit: ToolKit, case: MutationCase, allowed: set[Role]) -> None:
    original = kit.role
    try:
        for role in Role:
            if role in allowed:
                continue
            kit.role = role
            await kit.reopen()
            before = len(_posts(kit))
            result = await kit.call(case.tool, **_args(case))
            assert not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN
            assert len(_posts(kit)) == before
    finally:
        kit.role = original
        await kit.reopen()


async def read_only(kit: ToolKit, case: MutationCase) -> None:
    original = kit.read_only
    try:
        kit.read_only = True
        await kit.reopen()
        before = len(_posts(kit))
        result = await kit.call(case.tool, **_args(case))
        assert not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN
        assert len(_posts(kit)) == before
    finally:
        kit.read_only = original
        await kit.reopen()


async def out_of_scope_equals_missing(
    kit: ToolKit,
    case: MutationCase,
    *,
    scope_arg: str,
    missing_value: Any,
    hidden_value: Any,
) -> None:
    case.seed(kit.fake)
    missing = await kit.call(case.tool, **_args(case, **{scope_arg: missing_value}))
    hidden = await kit.call(case.tool, **_args(case, **{scope_arg: hidden_value}))
    assert missing.model_dump(exclude={"operation_id"}) == hidden.model_dump(
        exclude={"operation_id"}
    )
    assert missing.error and missing.error.code is ErrorCode.NOT_FOUND


async def replay(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    assert first.ok
    count = len(_posts(kit))
    second = await kit.call(case.tool, **args)
    assert second == first
    assert len(_posts(kit)) == count == case.posts
    assert case.effect(kit.fake, seed) == 1


async def payload_mismatch(kit: ToolKit, case: MutationCase, change: dict[str, Any]) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    assert (await kit.call(case.tool, **args)).ok
    changed = _args(case, **change)
    changed["operation_id"] = case.operation_id
    result = await kit.call(case.tool, **changed)
    assert not result.ok and result.error and result.error.code is ErrorCode.OPERATION_MISMATCH
    assert len(_posts(kit)) == case.posts
    assert case.effect(kit.fake, seed) == 1


async def concurrent_calls(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    route = next(r for r in kit.fake.app.routes if getattr(r, "path", "").endswith("{path:path}"))
    original_app = route.app
    original_endpoint = route.endpoint
    entered, release = asyncio.Event(), asyncio.Event()
    held = False

    async def hold_first_post(request: Any) -> Any:
        nonlocal held
        if request.method == "POST" and not held:
            held = True
            entered.set()
            await release.wait()
        return await original_endpoint(request)

    route.app = request_response(hold_first_post)
    first_task = asyncio.create_task(kit.call(case.tool, **args))
    await asyncio.wait_for(entered.wait(), timeout=2)
    second_task = asyncio.create_task(kit.call(case.tool, **args))
    try:
        second = await asyncio.wait_for(second_task, timeout=2)
    finally:
        release.set()
    first = await first_task
    route.app = original_app
    assert first.ok or second.ok
    for result in (first, second):
        if not result.ok:
            assert result.error and result.error.code is ErrorCode.OPERATION_IN_PROGRESS
    assert len(_posts(kit)) == case.posts
    assert case.effect(kit.fake, seed) == 1
    replayed = await kit.call(case.tool, **args)
    assert replayed.ok and len(_posts(kit)) == case.posts
    assert case.effect(kit.fake, seed) == 1


async def definitive_rejection(
    kit: ToolKit,
    case: MutationCase,
    endpoint: str,
    *,
    step_index: int = 0,
) -> None:
    seed = case.seed(kit.fake)
    selected = (case.step_endpoints or (endpoint,))[step_index]
    nth = _nth(case, endpoint, step_index)
    kit.fake.inject_fault(selected, "403", nth=nth)
    original_fault = kit.fake._fault

    def status_400(fault: str, request: Any, rule: Any = None) -> Any:
        if fault == "403":
            return JSONResponse({"success": "False", "message": "Rejected"}, status_code=400)
        return original_fault(fault, request, rule)

    kit.fake._fault = status_400
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    count = len(_posts(kit))
    retry = await kit.call(case.tool, **args)
    kit.fake._fault = original_fault
    assert not first.ok and first.error and first.error.code is ErrorCode.UPSTREAM_REJECTED
    assert retry == first
    assert count == step_index + 1
    assert len(_posts(kit)) == count
    expected_effect = (
        case.effect_after_step(kit.fake, seed, step_index)
        if case.effect_after_step is not None
        else 0
    )
    assert case.effect(kit.fake, seed) == expected_effect


async def retry_after_429(
    kit: ToolKit, case: MutationCase, endpoint: str, *, step_index: int = 0
) -> None:
    seed = case.seed(kit.fake)
    selected = (case.step_endpoints or (endpoint,))[step_index]
    kit.fake.inject_fault(selected, "429", nth=_nth(case, endpoint, step_index), retry_after=0)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    assert not first.ok and first.error and first.error.retryable
    second = await kit.call(case.tool, **args)
    assert second.ok and len(_posts(kit)) == case.posts + 1
    assert case.effect(kit.fake, seed) == 1


async def uncertain_retry(
    kit: ToolKit,
    case: MutationCase,
    endpoint: str,
    *,
    after: bool,
    step_index: int = 0,
    outcome_unknown_only: bool | None = None,
) -> None:
    seed = case.seed(kit.fake)
    selected = (case.step_endpoints or (endpoint,))[step_index]
    fault = "drop"
    original_fault = kit.fake._fault

    def request_drop(name: str, request: Any, rule: Any = None) -> Any:
        if name == "drop" and not after:
            raise httpx.ReadError(
                "request reached fake; response connection dropped", request=request
            )
        return original_fault(name, request, rule)

    kit.fake._fault = request_drop
    kit.fake.inject_fault(selected, fault, nth=_nth(case, endpoint, step_index), after=after)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    kit.fake._fault = original_fault
    assert not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    count = len(_posts(kit))
    retry = await kit.call(case.tool, **args)
    if after and case.reconciliation_supported and not outcome_unknown_only:
        assert retry.ok, retry
        assert len(_posts(kit)) == case.posts
        assert case.effect(kit.fake, seed) == 1
    else:
        assert not retry.ok and retry.error and retry.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert len(_posts(kit)) == count
        partial = (
            case.effect_after_step(kit.fake, seed, step_index)
            if case.effect_after_step is not None
            else 0
        )
        assert case.effect(kit.fake, seed) == partial
        third = await kit.call(case.tool, **args)
        assert not third.ok and third.error and third.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert len(_posts(kit)) == count


async def connect_timeout_retry(
    kit: ToolKit, case: MutationCase, endpoint: str, *, step_index: int = 0
) -> None:
    seed = case.seed(kit.fake)
    selected = (case.step_endpoints or (endpoint,))[step_index]
    kit.fake.inject_fault(selected, "connect_timeout", nth=_nth(case, endpoint, step_index))
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    assert not first.ok and first.error and first.error.retryable
    second = await kit.call(case.tool, **args)
    assert second.ok and len(_posts(kit)) == case.posts + 1
    assert case.effect(kit.fake, seed) == 1


async def restart_between_attempts(kit: ToolKit, case: MutationCase, endpoint: str) -> None:
    seed = case.seed(kit.fake)
    kit.fake.inject_fault(endpoint, "drop", after=True)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    assert not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    posts = len(_posts(kit))
    await kit.reopen()
    second = await kit.call(case.tool, **args)
    assert len(_posts(kit)) == posts + case.posts - 1
    assert case.effect(kit.fake, seed) == 1
    assert second.ok


async def no_customer_contact(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    result = await kit.call(case.tool, **_args(case))
    assert result.ok and case.effect(kit.fake, seed) == 1
    kit.fake.assert_no_customer_contact()


def read_output_safe(value: Any, *, declared: set[str], markers: tuple[str, ...] = ()) -> None:
    serialised = str(value)
    for marker in ("ticket_url", "ticket_url_key", "api_key", "X-API-Key", *markers):
        assert marker not in serialised
    if isinstance(value, dict):
        assert set(value) <= declared
        for child in value.values():
            read_output_safe(child, declared=declared, markers=markers)
    elif isinstance(value, list):
        for child in value:
            read_output_safe(child, declared=declared, markers=markers)


async def read_roles(kit: ToolKit, case: ReadCase) -> None:
    original = kit.role
    try:
        for role in Role:
            kit.role = role
            await kit.reopen()
            assert (await kit.call(case.tool, **case.arguments)).ok
    finally:
        kit.role = original
        await kit.reopen()


async def read_listing_hides_rows(kit: ToolKit, case: ReadCase) -> None:
    visible = case.seed_visible(kit.fake)
    baseline = await kit.call(case.tool, **case.arguments)
    hidden = case.seed_hidden(kit.fake)
    with_hidden = await kit.call(case.tool, **case.arguments)
    assert baseline == with_hidden
    assert case.visible_effect(kit.fake, visible)
    read_output_safe(
        with_hidden.model_dump(mode="json"),
        declared=case.declared_fields,
        markers=(kit.fake.api_key, *case.privacy_markers),
    )
    assert hidden is not None


async def read_hidden_equals_missing(kit: ToolKit, case: ReadCase) -> None:
    hidden = case.seed_hidden(kit.fake)
    denied = await kit.call(case.tool, **(case.hidden_arguments or case.arguments))
    missing = await kit.call(case.tool, **(case.missing_arguments or case.arguments))
    assert denied.model_dump(exclude={"operation_id"}) == missing.model_dump(
        exclude={"operation_id"}
    )
    assert hidden is not None


async def run_mutation_suite(case: MutationCase, kit: ToolKit | None = None) -> None:
    """One entry point for the common mutation checklist."""
    kit = kit or case.kit
    if kit is None:
        raise ValueError("MutationCase.kit or kit= is required")
    endpoint = case.step_endpoints[0] if case.step_endpoints else ""

    async def run(check: Any, *args: Any, **kwargs: Any) -> None:
        kit.fake.rows.clear()
        kit.fake.ids.clear()
        kit.fake.requests.clear()
        kit.fake.calls.clear()
        kit.fake.faults.clear()
        op_id = f"toolkit-suite-{secrets.token_hex(8)}"
        args_map = dict(case.arguments)
        if "operation_id" in args_map:
            args_map["operation_id"] = op_id
        isolated = replace(case, arguments=args_map, operation_id=op_id)
        await check(kit, isolated, *args, **kwargs)

    await run(forbidden_roles, {Role.ORCHESTRATOR, Role.OWNER})
    await run(read_only)
    await run(replay)
    change = {key: "modified" for key in case.arguments if key not in {"operation_id", "ticket_id"}}
    await run(payload_mismatch, change)
    await run(concurrent_calls)
    for scope_arg, missing_value, hidden_value in case.scope_checks:
        await run(
            out_of_scope_equals_missing,
            scope_arg=scope_arg,
            missing_value=missing_value,
            hidden_value=hidden_value,
        )
    if endpoint:
        for index in range(len(case.step_endpoints)):
            await run(definitive_rejection, endpoint, step_index=index)
            await run(retry_after_429, endpoint, step_index=index)
            await run(uncertain_retry, endpoint, after=True, step_index=index)
            await run(uncertain_retry, endpoint, after=False, step_index=index)
            await run(connect_timeout_retry, endpoint, step_index=index)
        await run(restart_between_attempts, endpoint)
    await run(no_customer_contact)


async def run_read_suite(case: ReadCase, kit: ToolKit | None = None) -> None:
    """One entry point for role, visibility and privacy assertions on read tools."""
    kit = kit or getattr(case, "kit", None)
    if kit is None:
        raise ValueError("ReadCase.kit or kit= is required")
    await read_roles(kit, case)
    await read_listing_hides_rows(kit, case)
    await read_hidden_equals_missing(kit, case)
