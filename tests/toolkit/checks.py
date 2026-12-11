"""Architecture section 5 and 6 assertions shared by feature tool tests.

Every expected result comes from ARCHITECTURE.md sections 5 and 6 and API-CONTRACT.md
section 4, never from what a tool happens to do. Each check raises ``AssertionError`` whose
message starts with a ``[tag]`` naming the rule that broke, so a failure can be told apart
from an unrelated crash.

Entry points: ``run_mutation_suite(case, kit)`` and ``run_read_suite(case, kit)``.
"""

from __future__ import annotations

import asyncio
import json
import math
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from typing import Any, NoReturn

import httpx
from starlette.responses import JSONResponse
from starlette.routing import request_response
from tests.fakes.itflow import CREATE_FAILURE, KEYS, UPDATE_FAILURE, FakeITFlow

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import (
    MUTATION_MIN_ROLE,
    ROLE_RANK,
    Role,
    ToolName,
    ToolResult,
    Verification,
)

from . import HiddenState, MutationCase, ReadCase, Refusal, ToolKit
from .annotations import EXPECTED_DESTRUCTIVE

ENVELOPE_KEYS = frozenset(
    {
        "ok",
        "operation_id",
        "entity_type",
        "entity_id",
        "data",
        "verification",
        "error",
        "code",
        "message",
        "retryable",
        "items",
        "warnings",
    }
)
HAS_WARNINGS = "warnings" in ToolResult.model_fields
SENSITIVE_NAMES = ("ticket_url", "ticket_url_key", "api_key", "X-API-Key")
_UPSTREAM_PREFIX = "UPSTREAM-BODY-"
_Check = Callable[[ToolKit, MutationCase], Awaitable[None]]


# --------------------------------------------------------------------------- helpers


def _fail(tag: str, detail: str) -> NoReturn:
    raise AssertionError(f"[{tag}] {detail}")


def _expect(condition: object, tag: str, detail: str) -> None:
    if not condition:
        _fail(tag, detail)


def _brief(result: ToolResult) -> str:
    code = result.error.code.value if result.error else None
    return f"ok={result.ok} code={code} verification={result.verification.value}"


def _posts(kit: ToolKit) -> list[dict[str, Any]]:
    return [entry for entry in kit.fake.requests if entry.get("method") == "POST"]


def _reset(fake: FakeITFlow) -> None:
    fake.rows.clear()
    fake.ids.clear()
    fake.requests.clear()
    fake.calls.clear()
    fake.faults.clear()
    fake.customer_events.clear()


def _args(case: MutationCase, **overrides: Any) -> dict[str, Any]:
    args = deepcopy(case.arguments)
    args.update(overrides)
    return args


def _fresh_id() -> str:
    return "toolkit-suite-" + secrets.token_hex(8)


def _fresh(case: MutationCase) -> MutationCase:
    op_id = _fresh_id()
    args = dict(case.arguments)
    if "operation_id" in args:
        args["operation_id"] = op_id
    return replace(case, arguments=args, operation_id=op_id)


def _steps(case: MutationCase, endpoint: str = "") -> tuple[str, ...]:
    if case.step_endpoints:
        return tuple(str(item) for item in case.step_endpoints)
    if endpoint:
        return (endpoint,)
    raise ValueError("MutationCase.step_endpoints is required (one entry per step)")


def _nth(case: MutationCase, endpoint: str, step_index: int) -> int:
    endpoints = _steps(case, endpoint)
    selected = endpoints[step_index]
    return 1 + sum(item == selected for item in endpoints[:step_index])


def _effect_after(case: MutationCase, fake: FakeITFlow, seed: Any, applied: int) -> int:
    """Effects expected when exactly the first ``applied`` steps were applied."""
    if applied >= len(case.step_endpoints or (None,)):
        return case.effect(fake, seed)
    if case.effect_after_step is not None:
        return case.effect_after_step(fake, seed, applied)
    if applied == 0:
        return 0
    raise ValueError("MutationCase.effect_after_step is required for multi-step tools")


def _allowed_roles(case: MutationCase) -> set[Role]:
    minimum = MUTATION_MIN_ROLE[ToolName(case.tool)]
    return {role for role in Role if ROLE_RANK[role] >= ROLE_RANK[minimum]}


@asynccontextmanager
async def _maybe_override(kit: ToolKit, overrides: dict[str, Any] | None) -> AsyncIterator[None]:
    if overrides:
        async with kit.override(**overrides):
            yield
    else:
        yield


def _drop_request_reached_fake(fake: FakeITFlow) -> Callable[[], None]:
    """Make ``drop`` faults raise after connecting (a read error), as a lost response."""
    original = fake._fault

    def patched(name: str, request: Any, rule: Any = None) -> Any:
        if name == "drop":
            raise httpx.ReadError(
                "request reached fake; response connection dropped", request=request
            )
        return original(name, request, rule)

    fake._fault = patched
    return lambda: setattr(fake, "_fault", original)


@contextmanager
def _upstream_answers(fake: FakeITFlow, token: str, status: int = 400) -> Iterator[None]:
    """Answer injected faults with a recognisable upstream body that must never leak."""
    original = fake._fault

    def patched(name: str, request: Any, rule: Any = None) -> Any:
        if name == "403":
            return JSONResponse({"success": "False", "message": token}, status_code=status)
        if name == "429":
            return JSONResponse(
                {"success": "False", "message": token},
                status_code=429,
                headers={"Retry-After": "0"},
            )
        return original(name, request, rule)

    fake._fault = patched
    try:
        yield
    finally:
        fake._fault = original


@contextmanager
def _lost_response(fake: FakeITFlow, *, after: bool) -> Iterator[None]:
    restore = _drop_request_reached_fake(fake) if not after else (lambda: None)
    try:
        yield
    finally:
        restore()


def _text_safe(
    texts: list[str], kit: ToolKit, arguments: dict[str, Any], tag: str, what: str
) -> None:
    forbidden: list[str] = [
        kit.fake.api_key,
        _UPSTREAM_PREFIX,
        CREATE_FAILURE[:30],
        UPDATE_FAILURE[:30],
        "MCP-REF:",
    ]
    for key, value in arguments.items():
        if key == "operation_id":
            continue
        if isinstance(value, str) and len(value) >= 4:
            forbidden.append(value)
        elif isinstance(value, int) and not isinstance(value, bool) and len(str(value)) >= 4:
            forbidden.append(str(value))
    for rows in kit.fake.rows.values():
        for row in rows:
            forbidden.extend(
                value for value in row.values() if isinstance(value, str) and len(value) >= 6
            )
    for text in texts:
        for item in forbidden:
            _expect(item not in text, tag, f"{what} contains {item[:20]!r}...: {text!r}")


def error_text_safe(
    result: ToolResult, kit: ToolKit, arguments: dict[str, Any], *, tag: str = "error-text"
) -> None:
    """Messages and warnings are the project's own text: no argument value, no upstream
    text, no secret."""
    texts = [result.error.message] if result.error else []
    texts.extend(_warnings(result))
    _text_safe(texts, kit, arguments, tag, "error message")


def _warnings(result: ToolResult) -> tuple[str, ...]:
    return tuple(getattr(result, "warnings", ()))


def _pending_warning(result: ToolResult, tag: str, kit: ToolKit, args: dict[str, Any]) -> None:
    """With the warnings contract a pending result must say why, in our own words."""
    if result.ok and HAS_WARNINGS:
        _expect(_warnings(result), tag, "a pending result must carry a warning saying why")
        error_text_safe(result, kit, args, tag=tag)


# --------------------------------------------------------------------------- mutation checks


async def forbidden_roles(
    kit: ToolKit, case: MutationCase, allowed: set[Role] | None = None
) -> None:
    allowed = _allowed_roles(case) if allowed is None else allowed
    seed = case.seed(kit.fake)
    for role in Role:
        if role in allowed:
            continue
        async with kit.override(role=role):
            before = len(kit.fake.requests)
            result = await kit.call(case.tool, **_args(case))
            _expect(
                not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN,
                "forbidden-role",
                f"role {role.value} must get forbidden, got {_brief(result)}",
            )
            _expect(
                len(kit.fake.requests) == before,
                "forbidden-role",
                f"role {role.value} reached ITFlow before authorization",
            )
            _expect(
                case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, 0),
                "forbidden-role",
                f"role {role.value} was refused but ITFlow changed",
            )


async def allowed_roles(kit: ToolKit, case: MutationCase) -> None:
    for role in sorted(_allowed_roles(case), key=lambda item: ROLE_RANK[item]):
        _reset(kit.fake)
        isolated = _fresh(case)
        seed = isolated.seed(kit.fake)
        async with kit.override(role=role):
            result = await kit.call(isolated.tool, **_args(isolated))
        _expect(result.ok, "allowed-role", f"role {role.value} is allowed: {_brief(result)}")
        _expect(
            isolated.effect(kit.fake, seed) == 1,
            "allowed-role",
            f"role {role.value}: expected exactly one effect",
        )


async def read_only(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    async with kit.override(read_only=True):
        before = len(kit.fake.requests)
        result = await kit.call(case.tool, **_args(case))
        _expect(
            not result.ok and result.error and result.error.code is ErrorCode.FORBIDDEN,
            "read-only",
            f"read_only must refuse mutations, got {_brief(result)}",
        )
        _expect(
            len(kit.fake.requests) == before,
            "read-only",
            "read_only mode reached ITFlow before authorization",
        )
        _expect(
            case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, 0),
            "read-only",
            "ITFlow changed in read_only mode",
        )


async def out_of_scope_equals_missing(
    kit: ToolKit,
    case: MutationCase,
    *,
    scope_arg: str,
    missing_value: Any,
    hidden_value: Any,
    overrides: dict[str, Any] | None = None,
    state: HiddenState | None = None,
) -> None:
    """Missing and out-of-scope entities answer alike, with and without spoofed arguments,
    and also when the hidden entity is in a state that makes the tool refuse."""
    variants = [{}] + ([dict(case.spoof_arguments)] if case.spoof_arguments else [])
    async with _maybe_override(kit, overrides):
        seed = case.seed(kit.fake)
        if state is not None and state.apply is not None:
            state.apply(kit.fake, seed)
        extra = dict(state.arguments or {}) if state is not None else {}
        for spoof in variants:
            spoof = {**spoof, **extra}
            missing_args = _args(case, **{scope_arg: missing_value}, **spoof)
            hidden_args = _args(case, **{scope_arg: hidden_value}, **spoof)
            missing = await kit.call(case.tool, **missing_args)
            hidden = await kit.call(case.tool, **hidden_args)
            how = f" (with {sorted(spoof)} sent by the agent)" if spoof else ""
            if state is not None:
                how += f" while the hidden entity is {state.name!r}"
            for label, result, args in (
                ("missing", missing, missing_args),
                ("out of scope", hidden, hidden_args),
            ):
                _expect(
                    not result.ok and result.error and result.error.code is ErrorCode.NOT_FOUND,
                    "scope-not-found",
                    f"{label} entity must give not_found{how}, got {_brief(result)}",
                )
                error_text_safe(result, kit, args, tag="scope-not-found")
            _expect(
                missing.model_dump_json(exclude={"operation_id"})
                == hidden.model_dump_json(exclude={"operation_id"}),
                "scope-indistinguishable",
                f"missing and out-of-scope entities answer differently{how}: "
                f"{missing.error!r} vs {hidden.error!r}",
            )
        _expect(
            not _posts(kit),
            "scope-not-found",
            "a POST was sent for a missing or out-of-scope entity",
        )
        _expect(
            case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, 0),
            "scope-not-found",
            "ITFlow changed for a missing or out-of-scope entity",
        )


async def refusal(kit: ToolKit, case: MutationCase, item: Refusal) -> None:
    seed = case.seed(kit.fake)
    if item.seed is not None:
        item.seed(kit.fake, seed)
    args = _args(case, **item.arguments)
    before_posts = len(_posts(kit))
    result = await kit.call(case.tool, **args)
    _expect(
        not result.ok and result.error and result.error.code is item.code,
        f"refusal:{item.name}",
        f"expected {item.code.value}, got {_brief(result)}",
    )
    _expect(
        len(_posts(kit)) == before_posts,
        f"refusal:{item.name}",
        "a refused call sent a POST",
    )
    if item.requests is not None:
        _expect(
            len(kit.fake.requests) <= item.requests,
            f"refusal:{item.name}",
            f"expected at most {item.requests} request(s) to ITFlow, got "
            f"{len(kit.fake.requests)} (validate before reading, C-04)",
        )
    error_text_safe(result, kit, args, tag=f"refusal:{item.name}")


async def replay(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(first.ok, "replay", f"the first call must succeed: {_brief(first)}")
    _expect(
        len(_posts(kit)) == case.posts,
        "replay",
        f"expected {case.posts} POST(s) for one call, saw {len(_posts(kit))}",
    )
    _expect(
        case.effect(kit.fake, seed) == 1,
        "replay",
        f"expected exactly one effect, found {case.effect(kit.fake, seed)}",
    )
    requests = len(kit.fake.requests)
    second = await kit.call(case.tool, **args)
    _expect(second == first, "replay", "a replay must return the stored result")
    _expect(
        len(kit.fake.requests) == requests,
        "replay",
        "a replay of a succeeded operation must not reach ITFlow (no prepare, no POST)",
    )


async def replay_after_restart(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(first.ok, "replay-restart", f"the first call must succeed: {_brief(first)}")
    await kit.reopen()
    requests = len(kit.fake.requests)
    second = await kit.call(case.tool, **args)
    _expect(second == first, "replay-restart", "after a restart the stored result must return")
    _expect(len(kit.fake.requests) == requests, "replay-restart", "a restart caused new requests")
    _expect(case.effect(kit.fake, seed) == 1, "replay-restart", "effect count changed")


def _default_change(case: MutationCase) -> dict[str, Any]:
    if case.mismatch_arguments:
        return dict(case.mismatch_arguments)
    for key, value in case.arguments.items():
        if key != "operation_id" and isinstance(value, str) and not key.endswith("_id"):
            return {key: value + " changed"}
    raise ValueError("set MutationCase.mismatch_arguments: no string argument to change")


async def payload_mismatch(
    kit: ToolKit, case: MutationCase, change: dict[str, Any] | None = None
) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(first.ok, "payload-mismatch", f"the first call must succeed: {_brief(first)}")
    changed = _args(case, **(change or _default_change(case)))
    changed["operation_id"] = case.operation_id
    requests = len(kit.fake.requests)
    result = await kit.call(case.tool, **changed)
    _expect(
        not result.ok and result.error and result.error.code is ErrorCode.OPERATION_MISMATCH,
        "payload-mismatch",
        f"same id with another payload must give operation_mismatch, got {_brief(result)}",
    )
    _expect(
        len(kit.fake.requests) == requests,
        "payload-mismatch",
        "operation_mismatch must be answered before prepare (no request at all)",
    )
    _expect(case.effect(kit.fake, seed) == 1, "payload-mismatch", "effect count changed")


async def _held_overlap(
    kit: ToolKit, case: MutationCase, args: dict[str, Any], tag: str
) -> ToolResult:
    """Hold the first POST of a call, make a second call overlap it, return the first."""
    route = next(r for r in kit.fake.app.routes if getattr(r, "path", "").endswith("{path:path}"))
    original_app, original_endpoint = route.app, route.endpoint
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
    try:
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
        except TimeoutError:
            _fail(tag, "the first call never reached its first POST")
        requests = len(kit.fake.requests)
        second = await asyncio.wait_for(kit.call(case.tool, **args), timeout=5)
        _expect(
            not second.ok and second.error and second.error.code is ErrorCode.OPERATION_IN_PROGRESS,
            tag,
            f"the overlapping call must give operation_in_progress, got {_brief(second)}",
        )
        _expect(
            len(kit.fake.requests) == requests,
            tag,
            "the overlapping call reached ITFlow while the first was in flight",
        )
    finally:
        release.set()
        first = await first_task
        route.app = original_app
    return first


async def concurrent_calls(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    args = _args(case, operation_id=case.operation_id)
    first = await _held_overlap(kit, case, args, "concurrency")
    _expect(first.ok, "concurrency", f"the first call must finish ok: {_brief(first)}")
    _expect(
        len(_posts(kit)) == case.posts,
        "concurrency",
        f"expected {case.posts} POST(s), saw {len(_posts(kit))}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "concurrency", "expected exactly one effect")
    replayed = await kit.call(case.tool, **args)
    _expect(replayed == first, "concurrency", "replay after the overlap must match the first")
    _expect(len(_posts(kit)) == case.posts, "concurrency", "replay sent a POST")


async def concurrent_retries(kit: ToolKit, case: MutationCase) -> None:
    """Two simultaneous retries of a retryable failure: only one continues (section 5)."""
    seed = case.seed(kit.fake)
    kit.fake.inject_fault(_steps(case)[0], "429", retry_after=0)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(
        not first.ok and first.error and first.error.retryable,
        "concurrent-retry",
        f"setup: expected a retryable failure, got {_brief(first)}",
    )
    winner = await _held_overlap(kit, case, args, "concurrent-retry")
    _expect(winner.ok, "concurrent-retry", f"the continuing retry must finish: {_brief(winner)}")
    _expect(
        len(_posts(kit)) == case.posts + 1,
        "concurrent-retry",
        f"expected {case.posts + 1} POSTs in total, saw {len(_posts(kit))}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "concurrent-retry", "expected exactly one effect")


async def output_safe(kit: ToolKit, case: MutationCase) -> None:
    """Results of writes are filtered too (C-11): no secret, no undeclared field."""
    seed = case.seed(kit.fake)
    markers = plant_markers(kit.fake)
    result = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(result.ok, "output", f"a normal call must succeed: {_brief(result)}")
    _expect(case.effect(kit.fake, seed) == 1, "output", "expected exactly one effect")
    read_output_safe(
        result.model_dump(mode="json"),
        declared=case.declared_fields,
        markers=(kit.fake.api_key, *markers),
    )


async def request_bodies(kit: ToolKit, case: MutationCase) -> None:
    """The POSTs of a normal call: order, keys, real client id, nothing that notifies."""
    seed = case.seed(kit.fake)
    steps = _steps(case)
    result = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(result.ok, "request-body", f"a normal call must succeed: {_brief(result)}")
    posts = _posts(kit)
    _expect(
        [str(entry["path"]) for entry in posts] == list(steps),
        "request-body",
        f"expected POSTs to {list(steps)}, saw {[entry['path'] for entry in posts]}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "request-body", "expected exactly one effect")
    for index, entry in enumerate(posts):
        body = entry["body"]
        _expect("ticket_notify" not in body, "customer-contact", "ticket_notify was sent (C-05)")
        if case.body_keys:
            _expect(
                set(body) == set(case.body_keys[index]),
                "request-body",
                f"step {index} body keys {sorted(body)} != expected "
                f"{sorted(case.body_keys[index])}",
            )
        if case.client_id is not None:
            _expect(
                "client_id" in body and int(body["client_id"]) == case.client_id,
                "request-body",
                f"step {index} sent client_id {body.get('client_id')!r}, the entity's is "
                f"{case.client_id}",
            )


async def already_satisfied(kit: ToolKit, case: MutationCase) -> None:
    if case.satisfied_arguments is None:
        return
    case.seed(kit.fake)
    first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(first.ok, "already-satisfied", f"the change must apply first: {_brief(first)}")
    posts = len(_posts(kit))
    args = _args(case, **case.satisfied_arguments, operation_id=_fresh_id())
    second = await kit.call(case.tool, **args)
    _expect(second.ok, "already-satisfied", f"nothing to change is ok: {_brief(second)}")
    _expect(
        len(_posts(kit)) == posts,
        "already-satisfied",
        "nothing to change must not POST",
    )
    _expect(
        second.verification is Verification.NOT_APPLICABLE,
        "already-satisfied",
        f"expected verification not_applicable, got {second.verification.value}",
    )


async def not_yet_satisfied(kit: ToolKit, case: MutationCase) -> None:
    if case.unsatisfied_arguments is None:
        return
    case.seed(kit.fake)
    first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(first.ok, "update-diff", f"the change must apply first: {_brief(first)}")
    posts = len(_posts(kit))
    args = _args(case, **case.unsatisfied_arguments, operation_id=_fresh_id())
    second = await kit.call(case.tool, **args)
    _expect(second.ok, "update-diff", f"a pending change must apply: {_brief(second)}")
    new = _posts(kit)[posts:]
    _expect(
        len(new) == case.unsatisfied_posts,
        "update-diff",
        f"a change that is not yet applied must POST {case.unsatisfied_posts} time(s), "
        f"saw {len(new)} (reported as already satisfied?)",
    )
    _expect(
        second.verification is Verification.VERIFIED,
        "update-diff",
        f"expected verified, got {second.verification.value}",
    )
    if case.unsatisfied_body_keys is not None and new:
        _expect(
            set(new[-1]["body"]) == set(case.unsatisfied_body_keys),
            "update-diff",
            f"body keys {sorted(new[-1]['body'])} != only what changed "
            f"{sorted(case.unsatisfied_body_keys)}",
        )


async def definitive_rejection(
    kit: ToolKit,
    case: MutationCase,
    endpoint: str = "",
    *,
    step_index: int = 0,
    mode: str = "400",
) -> None:
    status, code = {
        "400": (400, ErrorCode.UPSTREAM_REJECTED),
        "success_false": (200, ErrorCode.UPSTREAM_REJECTED),
        "403": (403, ErrorCode.UPSTREAM_DENIED),
    }[mode]
    seed = case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    kit.fake.inject_fault(selected, "403", nth=_nth(case, endpoint, step_index))
    args = _args(case, operation_id=case.operation_id)
    token = _UPSTREAM_PREFIX + secrets.token_hex(4)
    with _upstream_answers(kit.fake, token, status):
        first = await kit.call(case.tool, **args)
        count = len(_posts(kit))
        requests = len(kit.fake.requests)
        retry = await kit.call(case.tool, **args)
    tag = f"definitive:{mode}"
    _expect(
        count == step_index + 1,
        tag,
        f"expected {step_index + 1} POST(s) up to the rejected step, saw {count}",
    )
    _expect(
        not first.ok and first.error and first.error.code is code and not first.error.retryable,
        tag,
        f"expected a final {code.value}, got {_brief(first)}",
    )
    error_text_safe(first, kit, args, tag=tag)
    _expect(token not in first.model_dump_json(), tag, "the upstream message reached the agent")
    _expect(retry == first, tag, "a definitively failed operation must return the same error")
    _expect(
        len(_posts(kit)) == count and len(kit.fake.requests) == requests,
        tag,
        "a definitive failure was retried against ITFlow",
    )
    _expect(
        case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, step_index),
        tag,
        "effects do not match the steps applied before the rejection",
    )


async def retry_after_429(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    seed = case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    kit.fake.inject_fault(selected, "429", nth=_nth(case, endpoint, step_index), retry_after=0)
    args = _args(case, operation_id=case.operation_id)
    token = _UPSTREAM_PREFIX + secrets.token_hex(4)
    with _upstream_answers(kit.fake, token):
        first = await kit.call(case.tool, **args)
    _expect(
        not first.ok
        and first.error
        and first.error.code is ErrorCode.RATE_LIMITED
        and first.error.retryable,
        "rate-limit",
        f"429 must give a retryable rate_limited, got {_brief(first)}",
    )
    error_text_safe(first, kit, args, tag="rate-limit")
    _expect(
        len(_posts(kit)) == step_index + 1,
        "rate-limit",
        f"expected {step_index + 1} POST(s) before the 429, saw {len(_posts(kit))}",
    )
    _expect(
        case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, step_index),
        "rate-limit",
        "effects after a 429 do not match the steps already applied",
    )
    second = await kit.call(case.tool, **args)
    _expect(second.ok, "rate-limit", f"the retry must continue and succeed: {_brief(second)}")
    _expect(
        len(_posts(kit)) == case.posts + 1,
        "rate-limit",
        f"expected {case.posts + 1} POSTs (one per step plus the refused one), "
        f"saw {len(_posts(kit))}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "rate-limit", "expected exactly one effect")


async def connect_timeout_retry(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    seed = case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    kit.fake.inject_fault(selected, "connect_timeout", nth=_nth(case, endpoint, step_index))
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(
        not first.ok
        and first.error
        and first.error.retryable
        and first.error.code is not ErrorCode.OUTCOME_UNKNOWN,
        "connect-timeout",
        f"a connect failure is rejected and retryable, got {_brief(first)}",
    )
    _expect(
        case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, step_index),
        "connect-timeout",
        "effects after a connect failure do not match the steps already applied",
    )
    second = await kit.call(case.tool, **args)
    _expect(second.ok, "connect-timeout", f"the retry must succeed: {_brief(second)}")
    _expect(
        len(_posts(kit)) == case.posts + 1,
        "connect-timeout",
        f"expected {case.posts + 1} POSTs, saw {len(_posts(kit))}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "connect-timeout", "expected exactly one effect")


async def uncertain_retry(
    kit: ToolKit,
    case: MutationCase,
    endpoint: str = "",
    *,
    after: bool,
    step_index: int = 0,
    outcome_unknown_only: bool | None = None,
) -> None:
    """Lost response at one step.

    ``after=True``: the write was applied. If the tool can reconcile, the retry finds it,
    runs the remaining steps and ends ok with every step POSTed once. If not (by design),
    the retry is ``outcome_unknown`` with no POST.
    ``after=False``: the request was sent but not applied. Every retry is
    ``outcome_unknown`` and no step is POSTed again.
    """
    seed = case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    tag = "lost-after" if after else "lost-before"
    with _lost_response(kit.fake, after=after):
        kit.fake.inject_fault(selected, "drop", nth=_nth(case, endpoint, step_index), after=after)
        args = _args(case, operation_id=case.operation_id)
        first = await kit.call(case.tool, **args)
    count = len(_posts(kit))
    _expect(
        count == step_index + 1,
        tag,
        f"after an uncertain step {step_index}, {count} POST(s) were sent: nothing may run "
        f"after an uncertain step",
    )
    _expect(
        not first.ok
        and first.error
        and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        and not first.error.retryable,
        tag,
        f"a lost response must give outcome_unknown, got {_brief(first)}",
    )
    retry = await kit.call(case.tool, **args)
    reconcile = after and case.reconciliation_supported and not outcome_unknown_only
    if reconcile:
        _expect(
            retry.ok,
            tag,
            f"the retry must reconcile the applied write and finish ok: {_brief(retry)}",
        )
        _expect(
            len(_posts(kit)) == case.posts,
            tag,
            f"each step must be POSTed exactly once: expected {case.posts}, saw {len(_posts(kit))}",
        )
        _expect(case.effect(kit.fake, seed) == 1, tag, "expected exactly one effect")
        third = await kit.call(case.tool, **args)
        _expect(third == retry, tag, "a replay after reconciliation must match")
        _expect(len(_posts(kit)) == case.posts, tag, "a replay sent a POST")
        return
    for attempt in (retry, await kit.call(case.tool, **args)):
        _expect(
            not attempt.ok and attempt.error and attempt.error.code is ErrorCode.OUTCOME_UNKNOWN,
            tag,
            f"expected outcome_unknown on every retry, got {_brief(attempt)} "
            "(reconcile claims success without evidence?)",
        )
    _expect(
        len(_posts(kit)) == count,
        tag,
        "a step in unknown state was POSTed again",
    )
    applied = step_index + 1 if after else step_index
    _expect(
        case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, applied),
        tag,
        "effects do not match the steps that were really applied",
    )


async def restart_between_attempts(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    seed = case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    kit.fake.inject_fault(selected, "drop", nth=_nth(case, endpoint, step_index), after=True)
    args = _args(case, operation_id=case.operation_id)
    first = await kit.call(case.tool, **args)
    _expect(
        not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN,
        "restart",
        f"a lost response must give outcome_unknown, got {_brief(first)}",
    )
    posts = len(_posts(kit))
    await kit.reopen()
    second = await kit.call(case.tool, **args)
    if case.reconciliation_supported:
        _expect(second.ok, "restart", f"after a restart the retry must reconcile: {_brief(second)}")
        _expect(
            len(_posts(kit)) == case.posts,
            "restart",
            f"expected {case.posts} POSTs in total, saw {len(_posts(kit))}",
        )
        _expect(case.effect(kit.fake, seed) == 1, "restart", "expected exactly one effect")
    else:
        _expect(
            not second.ok and second.error and second.error.code is ErrorCode.OUTCOME_UNKNOWN,
            "restart",
            f"a tool that cannot reconcile stays outcome_unknown: {_brief(second)}",
        )
        _expect(len(_posts(kit)) == posts, "restart", "a POST was repeated after the restart")


def _alter(value: Any) -> Any:
    """A different value of the same kind, for the 'ITFlow stored something else' check."""
    if value is None:
        return "~"
    if isinstance(value, bool):
        return not value
    if isinstance(value, str):
        return "~" + value + "~"
    if isinstance(value, int | Decimal):
        return value + 1
    if isinstance(value, float) and math.isfinite(value):
        return value + 1.0
    raise TypeError(f"cannot alter a stored {type(value).__name__} value ({value!r:.20})")


@contextmanager
def _after_write(
    fake: FakeITFlow,
    endpoint: str,
    nth: int,
    mode: str,
    *,
    field: str | None = None,
    seen: set[str] | None = None,
    report: dict[str, str] | None = None,
) -> Iterator[None]:
    """Change what ITFlow stored right after one POST.

    ``noop``: the answer was a success but nothing was stored (C-02: ``count`` proves
    nothing). ``field``: ITFlow silently changed that sent field. ``record``: change
    nothing, only report which sent fields were stored.
    """
    original = fake._write
    counter = {"n": 0}

    def wrapper(target: Any, body: dict[str, Any]) -> Any:
        if str(target) != endpoint:
            return original(target, body)
        counter["n"] += 1
        if counter["n"] != nth:
            return original(target, body)
        before = {table: deepcopy(rows) for table, rows in fake.rows.items()}
        result = original(target, body)
        if mode == "noop":
            fake.rows.clear()
            fake.rows.update(before)
            return result
        for table, rows in fake.rows.items():
            key = KEYS.get(table, "")
            old = {row.get(key): row for row in before.get(table, [])}
            for row in rows:
                previous = old.get(row.get(key))
                for column in list(row):
                    if column == key or column.endswith("_at") or column not in body:
                        continue
                    if previous is not None and previous.get(column) == row[column]:
                        continue
                    if mode == "record" and seen is not None:
                        seen.add(column)
                    elif mode == "field" and column == field:
                        try:
                            row[column] = _alter(row[column])
                        except TypeError as exc:
                            if report is not None:
                                report[column] = str(exc)
                        else:
                            if report is not None:
                                report[column] = ""
        return result

    fake._write = wrapper  # type: ignore[method-assign]
    try:
        yield
    finally:
        fake._write = original  # type: ignore[method-assign]


async def verify_detects_noop(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    """A success answer without a stored change must never be reported as verified."""
    case.seed(kit.fake)
    selected = _steps(case, endpoint)[step_index]
    with _after_write(kit.fake, selected, _nth(case, endpoint, step_index), "noop"):
        result = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    tag = f"verify-noop:{step_index}"
    _expect(
        result.ok and result.verification is Verification.PENDING,
        tag,
        f"step {step_index}: ITFlow answered success but stored nothing; expected ok with "
        f"verification pending, got {_brief(result)} (verify does not re-read and compare?)",
    )
    _pending_warning(result, tag, kit, _args(case, operation_id=case.operation_id))
    _expect(
        len(_posts(kit)) == case.posts,
        tag,
        f"expected {case.posts} POSTs and no retry, saw {len(_posts(kit))}",
    )


async def verify_compares_fields(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    """Every field sent is compared with what ITFlow stored (one field altered at a time)."""
    selected = _steps(case, endpoint)[step_index]
    nth = _nth(case, endpoint, step_index)
    seen: set[str] = set()
    case.seed(kit.fake)
    with _after_write(kit.fake, selected, nth, "record", seen=seen):
        first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(first.ok, "verify-fields", f"a normal call must succeed: {_brief(first)}")
    for field in sorted(seen):
        _reset(kit.fake)
        isolated = _fresh(case)
        isolated.seed(kit.fake)
        report: dict[str, str] = {}
        with _after_write(kit.fake, selected, nth, "field", field=field, report=report):
            result = await kit.call(isolated.tool, **_args(isolated))
        _expect(
            field in report,
            "kit-error",
            f"KIT problem, not the tool: the stored field {field!r} was never altered "
            "(it vanished between the recording run and this one)",
        )
        _expect(
            not report[field],
            "kit-error",
            f"KIT problem, not the tool: the kit cannot alter field {field!r}: {report[field]}",
        )
        tag = f"verify-fields:{step_index}:{field}"
        _expect(
            result.ok and result.verification is Verification.PENDING,
            tag,
            f"ITFlow stored a different {field}; expected ok with verification pending, "
            f"got {_brief(result)} (verify does not compare this field?)",
        )
        _pending_warning(result, tag, kit, _args(isolated))
        _expect(
            len(_posts(kit)) == case.posts,
            tag,
            f"expected {case.posts} POSTs and no retry, saw {len(_posts(kit))}",
        )


async def silent_coercion(kit: ToolKit, case: MutationCase) -> None:
    """ITFlow turns a value into another one (API-CONTRACT.md): never claim success."""
    if case.coerced_arguments is None:
        return
    case.seed(kit.fake)
    args = _args(case, **case.coerced_arguments, operation_id=case.operation_id)
    result = await kit.call(case.tool, **args)
    _expect(
        result.ok and result.verification is Verification.PENDING,
        "coercion",
        f"ITFlow stored another value than the one sent; expected ok with verification "
        f"pending, got {_brief(result)}",
    )
    _pending_warning(result, "coercion", kit, args)
    _expect(
        len(_posts(kit)) == case.posts,
        "coercion",
        f"expected {case.posts} POST(s), saw {len(_posts(kit))}",
    )
    replayed = await kit.call(case.tool, **args)
    _expect(
        replayed == result and len(_posts(kit)) == case.posts,
        "coercion",
        "a replay must return the stored result without a POST",
    )


async def reconcile_ignores_other_operations(
    kit: ToolKit, case: MutationCase, endpoint: str = "", *, step_index: int = 0
) -> None:
    """A creation by operation A must never be taken for the creation of operation B."""
    seed = case.seed(kit.fake)
    first = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(first.ok, "reconcile-foreign", f"operation A must succeed: {_brief(first)}")
    selected = _steps(case, endpoint)[step_index]
    other = _args(case, **(case.foreign_arguments or {}), operation_id=_fresh_id())
    with _lost_response(kit.fake, after=False):
        kit.fake.inject_fault(selected, "drop", nth=_nth(case, endpoint, step_index))
        lost = await kit.call(case.tool, **other)
    _expect(
        not lost.ok and lost.error and lost.error.code is ErrorCode.OUTCOME_UNKNOWN,
        "reconcile-foreign",
        f"operation B: expected outcome_unknown, got {_brief(lost)}",
    )
    posts = len(_posts(kit))
    retry = await kit.call(case.tool, **other)
    _expect(
        not retry.ok and retry.error and retry.error.code is ErrorCode.OUTCOME_UNKNOWN,
        "reconcile-foreign",
        f"B's write was never applied; reconcile found A's entity and reported {_brief(retry)}",
    )
    _expect(len(_posts(kit)) == posts, "reconcile-foreign", "a POST was repeated")
    _expect(case.effect(kit.fake, seed) >= 1, "reconcile-foreign", "A's effect disappeared")


async def no_customer_contact(kit: ToolKit, case: MutationCase) -> None:
    seed = case.seed(kit.fake)
    result = await kit.call(case.tool, **_args(case))
    _expect(result.ok, "customer-contact", f"a normal call must succeed: {_brief(result)}")
    _expect(case.effect(kit.fake, seed) == 1, "customer-contact", "expected exactly one effect")
    for entry in _posts(kit):
        body = entry["body"]
        _expect("ticket_notify" not in body, "customer-contact", "ticket_notify was sent (C-05)")
        kind = body.get("ticket_reply_type")
        _expect(
            kind is None or kind == "Internal",
            "customer-contact",
            f"a note must be Internal, the POST sent {kind!r} (C-05)",
        )
    try:
        kit.fake.assert_no_customer_contact()
    except AssertionError as exc:
        _fail("customer-contact", str(exc)[:200])


# --------------------------------------------------------------------------- reads


def plant_markers(fake: FakeITFlow) -> list[str]:
    """Put recognisable secrets in columns that must never be returned.

    A tool that returns whole rows, or the wrong column, then shows them in its output.
    """
    markers: list[str] = []
    for table, rows in list(fake.rows.items()):
        for index, row in enumerate(rows):
            planted = {"internal_secret_note": f"MARKER-NOTE-{table}-{index}"}
            if table == "tickets":
                planted["ticket_url_key"] = f"MARKER-URLKEY-{index}"
                planted["ticket_url"] = f"https://example.invalid/guest/MARKER-URL-{index}"
            if table == "clients":
                planted["client_notes"] = f"MARKER-CLIENT-NOTES-{index}"
                planted["client_tax_id"] = f"MARKER-TAX-{index}"
            for column, value in planted.items():
                if not str(row.get(column, "")).startswith("MARKER-"):
                    row[column] = value
                markers.append(str(row[column]))
    return markers


def _undeclared_values(fake: FakeITFlow, declared: set[str]) -> list[str]:
    """String values of columns the tool does not declare, unless a declared column holds
    the same value somewhere (timestamps, names) so a legitimate output cannot clash."""
    shown = {
        str(v) for rows in fake.rows.values() for r in rows for k, v in r.items() if k in declared
    }
    return [
        str(v)
        for rows in fake.rows.values()
        for row in rows
        for k, v in row.items()
        if k not in declared and isinstance(v, str) and len(v) >= 6 and str(v) not in shown
    ]


def read_output_safe(
    value: Any, *, declared: set[str] | None, markers: tuple[str, ...] = ()
) -> None:
    """Search the whole serialised output, values included, and check every key."""
    text = json.dumps(value, sort_keys=True, default=str)
    for marker in (*SENSITIVE_NAMES, *markers):
        _expect(marker not in text, "privacy", f"{marker[:24]!r} appears in the output")
    allowed = None if declared is None else declared | ENVELOPE_KEYS

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            extra = set() if allowed is None else set(node) - allowed
            _expect(not extra, "privacy", f"undeclared field(s) returned: {sorted(extra)}")
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)


def _forbidden_values(kit: ToolKit, case: ReadCase, hidden: Any, visible: Any) -> tuple[str, ...]:
    values = [kit.fake.api_key, *plant_markers(kit.fake), *case.privacy_markers]
    values.extend(_undeclared_values(kit.fake, case.declared_fields))
    if isinstance(hidden, dict) and isinstance(visible, dict):
        own = {str(v) for v in visible.values()}
        values.extend(
            str(v) for v in hidden.values() if isinstance(v, str) and len(v) >= 6 and v not in own
        )
    return tuple(dict.fromkeys(values))


async def read_roles(kit: ToolKit, case: ReadCase) -> None:
    case.seed_visible(kit.fake)
    for role in Role:
        async with kit.override(role=role):
            result = await kit.call(case.tool, **case.arguments)
            _expect(result.ok, "read-roles", f"role {role.value} may read: {_brief(result)}")


async def read_listing_hides_rows(kit: ToolKit, case: ReadCase) -> None:
    visible = case.seed_visible(kit.fake)
    plant_markers(kit.fake)
    baseline = await kit.call(case.tool, **case.arguments)
    _expect(baseline.ok, "read-scope", f"the visible read must succeed: {_brief(baseline)}")
    items = (baseline.data or {}).get("items")
    _expect(items != [], "read-scope", "the visible row is missing from the listing")
    _expect(case.visible_effect(kit.fake, visible), "read-scope", "visible_effect is false")
    hidden = case.seed_hidden(kit.fake)
    forbidden = _forbidden_values(kit, case, hidden, visible)
    read_output_safe(
        baseline.model_dump(mode="json"), declared=case.declared_fields, markers=forbidden
    )
    with_hidden = await kit.call(case.tool, **case.arguments)
    _expect(with_hidden.ok, "read-scope", f"the read must still succeed: {_brief(with_hidden)}")
    _expect(
        baseline.model_dump_json() == with_hidden.model_dump_json(),
        "read-scope",
        "a hidden row changed the output (row, count or any other hint)",
    )
    read_output_safe(
        with_hidden.model_dump(mode="json"), declared=case.declared_fields, markers=forbidden
    )
    schema = await kit.published_output_schema(case.tool)
    _expect(schema, "read-scope", "no published output schema")


async def read_hidden_equals_missing(kit: ToolKit, case: ReadCase) -> None:
    hidden = case.seed_hidden(kit.fake)
    plant_markers(kit.fake)
    forbidden = _forbidden_values(kit, case, hidden, None)
    variants = [{}] + ([dict(case.spoof_arguments)] if case.spoof_arguments else [])
    for spoof in variants:
        denied_args = {**(case.hidden_arguments or case.arguments), **spoof}
        missing_args = {**(case.missing_arguments or case.arguments), **spoof}
        denied = await kit.call(case.tool, **denied_args)
        missing = await kit.call(case.tool, **missing_args)
        how = f" (with {sorted(spoof)} sent by the agent)" if spoof else ""
        for label, result, args in (
            ("hidden", denied, denied_args),
            ("missing", missing, missing_args),
        ):
            _expect(
                not result.ok and result.error and result.error.code is ErrorCode.NOT_FOUND,
                "read-not-found",
                f"{label} entity must give not_found{how}, got {_brief(result)}",
            )
            error_text_safe(result, kit, args, tag="read-not-found")
        _expect(
            denied.model_dump_json(exclude={"operation_id"})
            == missing.model_dump_json(exclude={"operation_id"}),
            "read-indistinguishable",
            f"hidden and missing answer differently{how}: {denied.error!r} vs {missing.error!r}",
        )
        read_output_safe(
            denied.model_dump(mode="json"), declared=case.declared_fields, markers=forbidden
        )


def _numbers(node: Any) -> Iterator[int]:
    if isinstance(node, bool):
        return
    if isinstance(node, int):
        yield node
    elif isinstance(node, dict):
        for child in node.values():
            yield from _numbers(child)
    elif isinstance(node, list):
        for child in node:
            yield from _numbers(child)


def _embedded_leaks(result: ToolResult, strings: tuple[str, ...], numbers: tuple[int, ...]) -> str:
    """What of another client's embedded items shows in ``result`` ('' when nothing)."""
    dumped = result.model_dump(mode="json")
    text = json.dumps(dumped, sort_keys=True)
    for hidden in strings:
        if hidden in text:
            return f"{hidden!r} of another client is in the output"
    found = set(_numbers(dumped)) & set(numbers)
    if found:
        return f"number(s) {sorted(found)} (id or total of hidden items) appear in the output"
    return ""


async def read_embedded_hidden(kit: ToolKit, case: ReadCase) -> None:
    """Items embedded in a readable container may belong to another client: they must
    leave no subject, id or total in the output."""
    assert case.embedded_seed is not None
    case.embedded_seed(kit.fake)
    plant_markers(kit.fake)
    async with _maybe_override(kit, {"scopes": case.embedded_scopes or {}}):
        result = await kit.call(case.tool, **(case.embedded_arguments or case.arguments))
    _expect(result.ok, "embedded", f"the container itself is readable: {_brief(result)}")
    leak = _embedded_leaks(result, case.embedded_hidden_strings, case.embedded_hidden_numbers)
    _expect(not leak, "embedded", leak)


async def embedded_in_mutation(kit: ToolKit, case: MutationCase) -> None:
    """A write result must not show items of another client held by the target or its
    project: not on the first call, the replay, an already-satisfied repeat, or the retry
    after a lost answer."""
    if case.embedded_seed is None:
        return
    if not (case.embedded_hidden_strings or case.embedded_hidden_numbers):
        _fail(
            "embedded-mutation",
            "KIT problem, not the tool: embedded_seed needs embedded_hidden_strings or "
            "embedded_hidden_numbers to look for",
        )
    scopes = {"scopes": case.embedded_scopes} if case.embedded_scopes is not None else None

    def build() -> Any:
        seed = case.seed(kit.fake)
        assert case.embedded_seed is not None
        case.embedded_seed(kit.fake, seed)
        return seed

    def scan(result: ToolResult, when: str) -> None:
        leak = _embedded_leaks(result, case.embedded_hidden_strings, case.embedded_hidden_numbers)
        _expect(not leak, "embedded-mutation", f"{when}: {leak}")

    async with _maybe_override(kit, scopes):
        build()
        args = _args(case, operation_id=case.operation_id)
        first = await kit.call(case.tool, **args)
        _expect(first.ok, "embedded-mutation", f"the call itself must work: {_brief(first)}")
        scan(first, "first call")
        scan(await kit.call(case.tool, **args), "replay")
        if case.satisfied_arguments is not None:
            repeat = await kit.call(
                case.tool, **_args(case, **case.satisfied_arguments, operation_id=_fresh_id())
            )
            _expect(repeat.ok, "embedded-mutation", f"an identical repeat works: {_brief(repeat)}")
            scan(repeat, "already-satisfied repeat")
        _reset(kit.fake)
        build()
        lost = _args(case, operation_id=_fresh_id())
        endpoint = _steps(case)[0]
        with _lost_response(kit.fake, after=True):
            kit.fake.inject_fault(endpoint, "drop", nth=_nth(case, "", 0), after=True)
            scan(await kit.call(case.tool, **lost), "lost answer")
        scan(await kit.call(case.tool, **lost), "retry after a lost answer")


# --------------------------------------------------------------------------- annotations


async def _published_annotations(kit: ToolKit, tool: str) -> tuple[Any, bool | None]:
    if tool not in EXPECTED_DESTRUCTIVE:
        _fail("annotations", f"KIT problem, not the tool: {tool!r} is not in the annotations table")
    listed = await kit.published_tool(tool)
    return listed.annotations, EXPECTED_DESTRUCTIVE[tool]


async def annotations(kit: ToolKit, case: MutationCase) -> None:
    """A mutation is not read-only, and its destructive hint is the table's value."""
    found, expected = await _published_annotations(kit, case.tool)
    _expect(found is not None, "annotations", f"{case.tool} publishes no annotations")
    _expect(
        found.read_only_hint is False,
        "annotations",
        f"{case.tool} writes: readOnlyHint is {found.read_only_hint!r}, expected False",
    )
    _expect(
        expected is None or found.destructive_hint is expected,
        "annotations",
        f"{case.tool}: destructiveHint is {found.destructive_hint!r}, expected {expected!r}",
    )


async def read_annotations(kit: ToolKit, case: ReadCase) -> None:
    """A read publishes readOnlyHint true and is never destructive."""
    found, expected = await _published_annotations(kit, case.tool)
    _expect(found is not None, "annotations", f"{case.tool} publishes no annotations")
    _expect(
        found.read_only_hint is True,
        "annotations",
        f"{case.tool} only reads: readOnlyHint is {found.read_only_hint!r}, expected True",
    )
    _expect(
        found.destructive_hint is not True and expected is not True,
        "annotations",
        f"{case.tool}: destructiveHint is {found.destructive_hint!r}, expected False",
    )


# --------------------------------------------------------------------------- MCP-REF


async def ref_declared(kit: ToolKit, case: MutationCase) -> None:
    """A step whose POST body carries MCP-REF must be declared in ``ref_steps``; the case
    cannot call ``ref_steps`` not applicable."""
    case.seed(kit.fake)
    result = await kit.call(case.tool, **_args(case, operation_id=case.operation_id))
    _expect(result.ok, "ref-declared", f"the call itself must work: {_brief(result)}")
    posts = _posts(kit)
    for index, entry in enumerate(posts):
        if "MCP-REF" in json.dumps(entry.get("body", {})) and index not in case.ref_steps:
            _fail(
                "ref-declared",
                f"step {index} sends an MCP-REF but ref_steps={case.ref_steps!r}; "
                "ref_steps cannot be not_applicable for a step that carries one",
            )


# --------------------------------------------------------------------------- expected_updated_at

EXPECTED = "expected_updated_at"
STAMP = "2026-01-01 00:00:00"
STALE = "2000-01-01 00:00:00"
CHANGED = "2026-01-02 00:00:00"


async def _takes_expected(kit: ToolKit, case: MutationCase) -> bool:
    listed = await kit.published_tool(case.tool)
    return EXPECTED in (listed.input_schema or {}).get("properties", {})


def _updated_key(row: dict[str, Any]) -> str:
    keys = [name for name in row if name.endswith("_updated_at")]
    if len(keys) != 1:
        _fail(
            "expected-updated-at",
            f"KIT problem, not the tool: updated_row must hold exactly one *_updated_at "
            f"column, found {keys}",
        )
    return keys[0]


def _stamped(case: MutationCase) -> MutationCase:
    """``case`` whose target row carries a known updated_at that the arguments quote."""
    if case.updated_row is None:
        _fail(
            "expected-updated-at",
            f"{case.tool} takes expected_updated_at, so the case must supply updated_row "
            "(the row of the entity it updates); the checks cannot be skipped",
        )
    row_of = case.updated_row

    def seed(fake: FakeITFlow) -> Any:
        planted = case.seed(fake)
        row = row_of(fake, planted)
        row[_updated_key(row)] = STAMP
        return planted

    return replace(case, seed=seed, arguments={**case.arguments, EXPECTED: STAMP})


async def expected_right(kit: ToolKit, case: MutationCase) -> None:
    if not await _takes_expected(kit, case):
        return
    stamped = _stamped(case)
    seed = stamped.seed(kit.fake)
    result = await kit.call(case.tool, **_args(stamped, operation_id=stamped.operation_id))
    _expect(
        result.ok,
        "expected-right",
        f"the entity's real updated_at must be accepted: {_brief(result)} "
        f"{result.error.message if result.error else ''}",
    )
    _expect(
        len(_posts(kit)) == case.posts,
        "expected-right",
        f"expected {case.posts} POST(s), saw {len(_posts(kit))}",
    )
    _expect(case.effect(kit.fake, seed) == 1, "expected-right", "expected exactly one effect")


async def expected_stale(kit: ToolKit, case: MutationCase) -> None:
    if not await _takes_expected(kit, case):
        return
    stamped = _stamped(case)
    seed = stamped.seed(kit.fake)
    args = _args(stamped, operation_id=stamped.operation_id, **{EXPECTED: STALE})
    result = await kit.call(case.tool, **args)
    _expect(
        not result.ok and result.error and result.error.code is ErrorCode.CONFLICT,
        "expected-stale",
        f"a stale expected_updated_at must give conflict, got {_brief(result)}",
    )
    error_text_safe(result, kit, args, tag="expected-stale")
    _expect(not _posts(kit), "expected-stale", "a POST was sent for a stale expected_updated_at")
    _expect(
        case.effect(kit.fake, seed) == _effect_after(case, kit.fake, seed, 0),
        "expected-stale",
        "ITFlow changed although expected_updated_at was stale",
    )


async def expected_lost(kit: ToolKit, case: MutationCase) -> None:
    """The write committed (updated_at moved), the answer was lost: the same operation
    repeated with the same, now outdated, expected_updated_at must still succeed."""
    if not await _takes_expected(kit, case):
        return
    await uncertain_retry(kit, _stamped(case), after=True, step_index=0)


async def expected_hidden(kit: ToolKit, case: MutationCase) -> None:
    """A stale expected_updated_at on a hidden entity answers like a missing entity."""
    if not await _takes_expected(kit, case):
        return
    if not case.scope_checks:
        _fail(
            "expected-hidden",
            f"{case.tool} takes expected_updated_at, so the case needs scope_checks",
        )
    first = case.scope_checks[0]
    await out_of_scope_equals_missing(
        kit,
        case,
        scope_arg=first[0],
        missing_value=first[1],
        hidden_value=first[2],
        overrides=first[3] if len(first) > 3 else None,
        state=HiddenState("stale expected_updated_at", None, {EXPECTED: STALE}),
    )


@contextmanager
def _change_after_read(fake: FakeITFlow, key: str, old: str, new: str) -> Iterator[dict[str, bool]]:
    """Change column ``key`` of the row holding ``old`` right after the first GET that
    returned it: a second writer acting between the tool's reads."""
    original = fake._dispatch
    state = {"done": False}

    async def wrapper(request: Any, path: str, body: Any, params: Any, entry: Any) -> Any:
        response = await original(request, path, body, params, entry)
        if not state["done"] and request.method == "GET":
            text = bytes(getattr(response, "body", b"")).decode("utf-8", "ignore")
            if key in text and old in text:
                for rows in fake.rows.values():
                    for row in rows:
                        if row.get(key) == old:
                            row[key] = new
                state["done"] = True
        return response

    fake._dispatch = wrapper
    try:
        yield state
    finally:
        del fake._dispatch


async def expected_race(kit: ToolKit, case: MutationCase) -> None:
    """The entity changes between prepare and precheck: conflict and no POST."""
    if not await _takes_expected(kit, case):
        return
    stamped = _stamped(case)
    seed = stamped.seed(kit.fake)
    assert stamped.updated_row is not None
    key = _updated_key(stamped.updated_row(kit.fake, seed))
    with _change_after_read(kit.fake, key, STAMP, CHANGED) as state:
        result = await kit.call(case.tool, **_args(stamped, operation_id=stamped.operation_id))
    _expect(
        state["done"],
        "expected-race",
        "KIT problem, not the tool: no read of the entity was seen to change it after",
    )
    _expect(
        not result.ok and result.error and result.error.code is ErrorCode.CONFLICT,
        "expected-race",
        f"a change between prepare and precheck must give conflict, got {_brief(result)}",
    )
    _expect(not _posts(kit), "expected-race", "a POST was sent after the entity changed")


# --------------------------------------------------------------------------- suites


def mutation_checks(case: MutationCase) -> list[tuple[str, _Check]]:
    """The full checklist for ``case`` as ``(name, check)`` pairs."""
    steps = _steps(case)
    if len(steps) != case.posts:
        raise ValueError("MutationCase.posts must equal len(step_endpoints)")
    if case.body_keys and len(case.body_keys) != len(steps):
        raise ValueError("MutationCase.body_keys needs one entry per step")
    required = {
        "scope_checks": bool(case.scope_checks),
        "refusals": bool(case.refusals),
        "body_keys": bool(case.body_keys),
        "client_id": case.client_id is not None,
        "ref_steps": bool(case.ref_steps),
        "satisfied_arguments": case.satisfied_arguments is not None,
        "coerced_arguments": case.coerced_arguments is not None,
        "hidden_states": bool(case.hidden_states),
        "embedded_seed": case.embedded_seed is not None,
    }
    missing = [
        name for name, given in required.items() if not given and name not in case.not_applicable
    ]
    if missing:
        raise ValueError(
            f"MutationCase must supply {missing} or say why not in not_applicable "
            "({field: reason}); a check cannot be forgotten silently"
        )
    if case.is_update:
        names = {item.name: item for item in case.refusals}
        for needed in ("no_fields", "only_expected_updated_at"):
            if needed not in names or names[needed].code is not ErrorCode.INVALID_INPUT:
                raise ValueError(f"an update case needs an invalid_input refusal {needed!r}")
            if names[needed].requests != 0:
                raise ValueError(f"refusal {needed!r} must demand requests=0")
        if case.satisfied_arguments is None:
            raise ValueError("an update case needs satisfied_arguments (identical repeat)")
    checks: list[tuple[str, _Check]] = [
        ("forbidden_roles", forbidden_roles),
        ("allowed_roles", allowed_roles),
        ("read_only", read_only),
        ("request_bodies", request_bodies),
        ("replay", replay),
        ("replay_after_restart", replay_after_restart),
        ("payload_mismatch", payload_mismatch),
        ("concurrency", concurrent_calls),
        ("concurrent_retry", concurrent_retries),
        ("output", output_safe),
        ("annotations", annotations),
        ("ref_declared", ref_declared),
        ("embedded_mutation", embedded_in_mutation),
        ("expected_right", expected_right),
        ("expected_stale", expected_stale),
        ("expected_lost", expected_lost),
        ("expected_hidden", expected_hidden),
        ("expected_race", expected_race),
    ]

    def bind(function: Callable[..., Awaitable[None]], **kwargs: Any) -> _Check:
        async def run(kit: ToolKit, isolated: MutationCase) -> None:
            await function(kit, isolated, **kwargs)

        return run

    for position, entry in enumerate(case.scope_checks):
        scope_arg, missing_value, hidden_value = entry[:3]
        overrides = entry[3] if len(entry) > 3 else None
        checks.append(
            (
                f"scope:{position}",
                bind(
                    out_of_scope_equals_missing,
                    scope_arg=scope_arg,
                    missing_value=missing_value,
                    hidden_value=hidden_value,
                    overrides=overrides,
                ),
            )
        )
    checks.extend((f"refusal:{item.name}", bind(refusal, item=item)) for item in case.refusals)
    if case.scope_checks:
        first = case.scope_checks[0]
        checks.extend(
            (
                f"hidden_state:{state.name}",
                bind(
                    out_of_scope_equals_missing,
                    scope_arg=first[0],
                    missing_value=first[1],
                    hidden_value=first[2],
                    overrides=first[3] if len(first) > 3 else None,
                    state=state,
                ),
            )
            for state in case.hidden_states
        )
    if case.satisfied_arguments is not None:
        checks.append(("already_satisfied", already_satisfied))
    if case.unsatisfied_arguments is not None:
        checks.append(("update_diff", not_yet_satisfied))
    if case.coerced_arguments is not None:
        checks.append(("coercion", silent_coercion))
    for index in range(len(steps)):
        for mode in ("400", "success_false", "403"):
            checks.append(
                (
                    f"definitive:{index}:{mode}",
                    bind(definitive_rejection, step_index=index, mode=mode),
                )
            )
        checks.append((f"rate_limit:{index}", bind(retry_after_429, step_index=index)))
        checks.append((f"connect_timeout:{index}", bind(connect_timeout_retry, step_index=index)))
        checks.append((f"lost_after:{index}", bind(uncertain_retry, after=True, step_index=index)))
        checks.append(
            (f"lost_before:{index}", bind(uncertain_retry, after=False, step_index=index))
        )
        checks.append((f"restart:{index}", bind(restart_between_attempts, step_index=index)))
        checks.append((f"verify_noop:{index}", bind(verify_detects_noop, step_index=index)))
        checks.append((f"verify_fields:{index}", bind(verify_compares_fields, step_index=index)))
    checks.extend(
        (f"reconcile_foreign:{index}", bind(reconcile_ignores_other_operations, step_index=index))
        for index in case.ref_steps
    )
    checks.append(("customer_contact", no_customer_contact))
    return checks


async def run_mutation_suite(
    case: MutationCase, kit: ToolKit | None = None, *, only: str | None = None
) -> None:
    """One entry point for the common mutation checklist.

    ``only`` runs one check by full name (``"lost_after:1"``) or by family (``"lost_after"``).
    Each check starts from an empty fake with a fresh operation id.
    """
    kit = kit or case.kit
    if kit is None:
        raise ValueError("MutationCase.kit or kit= is required")
    selected = [
        (name, check)
        for name, check in mutation_checks(case)
        if only is None or name == only or name.split(":")[0] == only
    ]
    if not selected:
        raise ValueError(f"no check named {only!r}")
    for name, check in selected:
        _reset(kit.fake)
        try:
            await check(kit, _fresh(case))
        except AssertionError as exc:
            raise AssertionError(f"{name}: {exc}") from None
        finally:
            _reset(kit.fake)


def read_checks(case: ReadCase) -> list[tuple[str, Callable[[ToolKit, ReadCase], Awaitable[None]]]]:
    checks: list[tuple[str, Callable[[ToolKit, ReadCase], Awaitable[None]]]] = [
        ("read_roles", read_roles),
        ("read_scope", read_listing_hides_rows),
        ("read_annotations", read_annotations),
    ]
    if case.missing_arguments is not None:
        checks.append(("read_hidden_equals_missing", read_hidden_equals_missing))
    elif "missing_arguments" not in case.not_applicable:
        raise ValueError(
            "ReadCase.missing_arguments is required for single reads; a listing says "
            "not_applicable={'missing_arguments': 'listing'}"
        )
    if case.embedded_seed is not None:
        checks.append(("read_embedded", read_embedded_hidden))
    elif "embedded_seed" not in case.not_applicable:
        raise ValueError(
            "ReadCase.embedded_seed is required (items of another client inside a container) "
            "or not_applicable={'embedded_seed': reason}"
        )
    return checks


async def run_read_suite(
    case: ReadCase, kit: ToolKit | None = None, *, only: str | None = None
) -> None:
    """One entry point for role, visibility and privacy assertions on read tools."""
    kit = kit or case.kit
    if kit is None:
        raise ValueError("ReadCase.kit or kit= is required")
    selected = [(n, c) for n, c in read_checks(case) if only is None or n == only]
    if not selected:
        raise ValueError(f"no check named {only!r}")
    for name, check in selected:
        _reset(kit.fake)
        try:
            await check(kit, case)
        except AssertionError as exc:
            raise AssertionError(f"{name}: {exc}") from None
        finally:
            _reset(kit.fake)
