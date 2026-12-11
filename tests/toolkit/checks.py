"""Architecture section 5 and 6 assertions shared by feature tool tests."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Role

from . import MutationCase, ToolKit


def _posts(kit: ToolKit) -> list[dict[str, Any]]:
    return [entry for entry in kit.fake.requests if entry.get("method") == "POST"]


def _args(case: MutationCase, **overrides: Any) -> dict[str, Any]:
    args = deepcopy(case.arguments)
    args.update(overrides)
    return args


async def forbidden_roles(kit: ToolKit, case: MutationCase, allowed: set[Role]) -> None:
    for role in Role:
        if role in allowed:
            continue
        kit.role = role
        await kit.reopen()
        before = len(_posts(kit))
        result = await kit.call(case.tool, **_args(case))
        assert not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN
        assert len(_posts(kit)) == before


async def read_only(kit: ToolKit, case: MutationCase) -> None:
    kit.read_only = True
    await kit.reopen()
    before = len(_posts(kit))
    result = await kit.call(case.tool, **_args(case))
    assert not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN
    assert len(_posts(kit)) == before


async def out_of_scope_equals_missing(
    kit: ToolKit, case: MutationCase, *, scope_arg: str, missing_value: Any, hidden_value: Any
) -> None:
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
    assert case.effect(kit.fake, seed)


async def payload_mismatch(kit: ToolKit, case: MutationCase, change: dict[str, Any]) -> None:
    case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    assert (await kit.call(case.tool, **args)).ok
    changed = _args(case, **change)
    changed["operation_id"] = case.operation_id
    result = await kit.call(case.tool, **changed)
    assert not result.ok and result.error and result.error.code is ErrorCode.OPERATION_MISMATCH
    assert len(_posts(kit)) == case.posts


async def concurrent_calls(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first, second = await asyncio.gather(kit.call(case.tool, **args), kit.call(case.tool, **args))
    assert first.ok or second.ok
    if not first.ok:
        assert first.error and first.error.code is ErrorCode.OPERATION_IN_PROGRESS
    if not second.ok:
        assert second.error and second.error.code is ErrorCode.OPERATION_IN_PROGRESS
    assert len(_posts(kit)) == case.posts
    assert case.effect(kit.fake, seed)


async def definitive_rejection(kit: ToolKit, case: MutationCase, endpoint: str) -> None:
    case.seed(kit.fake)
    kit.fake.inject_fault(endpoint, "404")
    first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    count = len(_posts(kit))
    second = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    assert not first.ok and first == second
    assert len(_posts(kit)) == count == 1


async def retry_after_429(kit: ToolKit, case: MutationCase, endpoint: str) -> None:
    seed = case.seed(kit.fake)
    kit.fake.inject_fault(endpoint, "429", retry_after=0)
    first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    assert not first.ok and first.error and first.error.retryable
    second = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    assert second.ok and len(_posts(kit)) == case.posts + 1
    assert case.effect(kit.fake, seed)


async def uncertain_retry(kit: ToolKit, case: MutationCase, endpoint: str, *, after: bool) -> None:
    seed = case.seed(kit.fake)
    kit.fake.inject_fault(endpoint, "drop" if after else "connect_timeout", after=after)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    if after:
        assert not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN, first
    else:
        assert not first.ok and first.error and first.error.retryable, first
    count = len(_posts(kit))
    second = await kit.call(case.tool, **args)
    assert len(_posts(kit)) <= count + case.posts
    if after:
        assert case.effect(kit.fake, seed)
        assert len(_posts(kit)) == count + case.posts - 1
    else:
        assert second.ok and case.effect(kit.fake, seed)


async def restart_between_attempts(kit: ToolKit, case: MutationCase, endpoint: str) -> None:
    seed = case.seed(kit.fake)
    kit.fake.inject_fault(endpoint, "drop", after=True)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    assert not first.ok
    posts = len(_posts(kit))
    await kit.reopen()
    second = await kit.call(case.tool, **args)
    assert len(_posts(kit)) == posts + case.posts - 1
    assert case.effect(kit.fake, seed)
    assert second.ok or (second.error and second.error.code is ErrorCode.OUTCOME_UNKNOWN)


async def no_customer_contact(kit: ToolKit, case: MutationCase) -> None:
    case.seed(kit.fake)
    result = await kit.call(case.tool, **_args(case))
    assert result.ok
    kit.fake.assert_no_customer_contact()


def read_output_safe(value: Any, *, declared: set[str]) -> None:
    forbidden = {"ticket_url", "ticket_url_key", "api_key", "X-API-Key"}
    if isinstance(value, dict):
        assert not forbidden.intersection(value)
        assert set(value) <= declared
        for child in value.values():
            read_output_safe(child, declared=declared)
    elif isinstance(value, list):
        for child in value:
            read_output_safe(child, declared=declared)
