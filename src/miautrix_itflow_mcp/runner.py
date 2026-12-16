"""Audited read and idempotent mutation pipeline."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from .models import (
    LOCAL_WRITES,
    MAX_WARNING_LENGTH,
    MAX_WARNINGS,
    UNSCOPED_READS,
    Identity,
    Scope,
    ToolName,
    ToolResult,
    Verification,
)
from .observability import CALL_LOGGER, allowed_fields
from .ports import (
    IdentityProvider,
    ITFlowApi,
    Plan,
    Policy,
    ReadKind,
    ReadOutcome,
    VerifiedEntity,
)
from .runtime import GenerationLease, RuntimeSnapshot
from .storage import Database
from .storage.database import load_warnings
from .text import operation_ref

_LOG = logging.getLogger(__name__)
_CALL_LOG = logging.getLogger(CALL_LOGGER)
"""Per-call structured lines. Its level is set by ``configure_logging``; see ``CALL_LOGGER``."""

WARNING_UNREAD = "The write was accepted but could not be re-read; check it in ITFlow."
"""Fixed warning when ``verify`` raised after a successful POST."""
WARNING_UNRECORDED = (
    "The write was accepted but its outcome could not be fully recorded; check it in ITFlow."
)
WARNING_EXPIRED = "Stored result details have expired; entity data is no longer stored."
WARNING_AUDIT_FAILED = "The audit record could not be saved; contact the administrator."
WARNING_AUDIT_PENDING = (
    "The audit record could not be confirmed before the response deadline; it may still be saved."
)
AUDIT_FAILURE_MESSAGE = "The request was refused, but its audit record could not be saved."
_ATTEMPTED_REPLAY_TIMEOUT_SECONDS = 20.0
_IDENTITY_RATE_WINDOW_SECONDS = 60.0
"""Fixed warning when the runner could not store the result of a confirmed write."""


class OperationRunner:
    """Execute calls with scope enforcement, idempotency, and minimal audit.

    A small deliberate uncertainty window remains between committing ``attempting``
    and invoking the upstream POST: a crash there is indistinguishable from a sent
    request, so recovery reconciles and never reposts after a miss.
    """

    def __init__(
        self,
        identities: IdentityProvider,
        policy: Policy,
        api: ITFlowApi,
        database: Database,
        *,
        runtime: RuntimeSnapshot | None = None,
        shutdown_timeout: float = 10.0,
    ) -> None:
        self.identities = identities
        self.policy = policy
        self.api = api
        self.database = database
        self.runtime = runtime
        self.shutdown_timeout = shutdown_timeout
        self._owned: set[asyncio.Task[ToolResult]] = set()
        self._audits: set[asyncio.Task[bool]] = set()
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._identity_calls: dict[str, int] = {}
        self._identity_starts: dict[str, deque[float]] = {}

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        started = time.monotonic()
        identity: Identity | None = None
        error: AppError | None = None
        scope: Scope | None = None
        entity_id: int | None = None
        admitted = False
        runtime_tokens = None
        try:
            identity = self.identities.current()
            if self.runtime is not None:
                runtime_tokens = self.runtime.begin_operation(identity.name)
            self.policy.authorize_tool(identity, tool)
            self._admit_identity(identity)
            admitted = True
            outcome = await call(identity)
            if tool is ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS and tool in LOCAL_WRITES:
                if (
                    outcome.kind is not ReadKind.UNSCOPED
                    or outcome.entity_type != "credential_metadata_request"
                ):
                    raise AppError(
                        ErrorCode.INTERNAL,
                        "An unscoped result is invalid for this tool.",
                    )
                result = ToolResult(
                    ok=True,
                    entity_type=outcome.entity_type,
                    data=outcome.data,
                    warnings=_clean(outcome.warnings),
                )
            elif outcome.kind is ReadKind.SINGLE:
                if outcome.scope is None or outcome.entity_id is None:
                    raise AppError(ErrorCode.INTERNAL, "The read result has no scope.")
                scope = outcome.scope
                entity_id = outcome.entity_id
                self.policy.authorize_scope(identity, tool, outcome.scope)
                result = ToolResult(
                    ok=True,
                    entity_type=outcome.entity_type,
                    entity_id=outcome.entity_id,
                    data=outcome.data,
                    warnings=_clean(outcome.warnings),
                )
            elif outcome.kind is ReadKind.LISTING:
                if outcome.parent is not None:
                    scope = outcome.parent
                    self.policy.authorize_scope(identity, tool, outcome.parent)
                # A listing says nothing about what the scope filter removed, not even
                # that it removed something: an out-of-scope entity must leave the output
                # byte-identical, which is what the shared read guarantees assert. The
                # caller diagnoses an empty listing with its own scope, which
                # ``itflow_health`` reports.
                result = ToolResult(
                    ok=True,
                    entity_type=outcome.entity_type,
                    data={
                        "items": [
                            item.data
                            for item in outcome.items
                            if self.policy.allows(identity, item.scope)
                        ]
                    },
                    warnings=_clean(outcome.warnings),
                )
            elif tool in UNSCOPED_READS:
                result = ToolResult(
                    ok=True,
                    entity_type=outcome.entity_type,
                    data=outcome.data,
                    warnings=_clean(outcome.warnings),
                )
            else:
                raise AppError(ErrorCode.INTERNAL, "An unscoped result is invalid for this tool.")
            return result
        except AppError as exc:
            error = exc
            return ToolResult.failure(exc)
        except Exception:
            error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            return ToolResult.failure(error)
        except asyncio.CancelledError:
            error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            raise
        finally:
            if identity is not None and admitted:
                self._release_identity(identity)
            try:
                await self._audit_owned(
                    identity,
                    tool,
                    None,
                    None,
                    _audit_outcome(error) if error else "succeeded",
                    error,
                    started,
                    scope,
                    entity_id,
                )
            finally:
                if runtime_tokens is not None and self.runtime is not None:
                    await self.runtime.end_operation(runtime_tokens)

    async def mutate(
        self,
        tool: ToolName,
        operation_id: str,
        payload: Mapping[str, Any],
        prepare: Callable[[Identity, str], Awaitable[Plan]],
    ) -> ToolResult:
        started = time.monotonic()
        identity: Identity | None = None
        payload_hash: str | None = None
        scope: Scope | None = None
        owned_task: asyncio.Task[ToolResult] | None = None
        stored_warnings: tuple[str, ...] = ()
        invocation_audit_key: str | None = None
        admitted = False
        runtime_tokens = None
        try:
            identity = self.identities.current()
            if self.runtime is not None:
                runtime_tokens = self.runtime.begin_operation(identity.name)
            self.policy.authorize_tool(identity, tool)
            self._admit_identity(identity)
            admitted = True
            payload_hash = _payload_hash(tool, payload)
            invocation_audit_key = uuid.uuid4().hex
            replay_deadline = asyncio.get_running_loop().time() + _ATTEMPTED_REPLAY_TIMEOUT_SECONDS
            if self._closing:
                raise AppError(
                    ErrorCode.OPERATION_IN_PROGRESS,
                    "The operation runner is shutting down; retry this operation later.",
                    retryable=True,
                )
            try:
                async with asyncio.timeout_at(replay_deadline):
                    prior = await self.database.lookup(identity.name, operation_id)
            except Exception:
                history_error = AppError(
                    ErrorCode.INTERNAL,
                    "Operation history is unavailable. No request was sent; retry safely with "
                    "the same operation ID.",
                    retryable=True,
                )
                audit_saved = await self._audit_before_deadline(
                    replay_deadline,
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "failed",
                    history_error,
                    started,
                    None,
                    audit_key=invocation_audit_key,
                )
                result = ToolResult.failure(history_error, operation_id)
                return (
                    _with_audit_warning(result, pending=audit_saved is None)
                    if audit_saved is not True
                    else result
                )
            if prior is not None:
                scope = _scope_from_record(prior)
                if prior["payload_hash"] != payload_hash:
                    raise AppError(
                        ErrorCode.OPERATION_MISMATCH,
                        "This operation ID was used with different input.",
                    )
                state = str(prior["status"])
                if state == "succeeded":
                    scope = _scope_from_record(prior)
                    self.policy.authorize_scope(identity, tool, scope)
                    replay = self._replay(prior, operation_id)
                    await self._audit_later(
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        "succeeded",
                        None,
                        started,
                        scope,
                        replay.entity_id,
                        audit_key=invocation_audit_key,
                    )
                    return replay
                if state == "pending":
                    raise AppError(
                        ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
                    )
                if state == "failed" and not bool(prior["retryable"]):
                    stored_warnings = load_warnings(prior.get("warnings_json"))
                    raise _stored_error(prior)

            attempted_before_prepare = False
            if prior is not None:
                try:
                    async with asyncio.timeout_at(replay_deadline):
                        attempted_before_prepare = await self.database.has_attempted_step(
                            identity.name, operation_id
                        )
                except Exception:
                    history_error = (
                        _unknown_error()
                        if str(prior["status"]) == "unknown"
                        else AppError(
                            ErrorCode.INTERNAL,
                            "Operation history is unavailable. No request was sent; retry safely "
                            "with the same operation ID.",
                            retryable=True,
                        )
                    )
                    audit_saved = await self._audit_before_deadline(
                        replay_deadline,
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        "failed",
                        history_error,
                        started,
                        scope,
                        audit_key=invocation_audit_key,
                    )
                    result = ToolResult.failure(history_error, operation_id, stored_warnings)
                    return (
                        _with_audit_warning(result, pending=audit_saved is None)
                        if audit_saved is not True
                        else result
                    )
            if attempted_before_prepare:
                plan: Plan | None = None
                scope_authorized = False
                try:
                    async with asyncio.timeout_at(replay_deadline):
                        ref = operation_ref(
                            identity, operation_id, await self.database.reference_secret()
                        )
                        plan = await prepare(identity, ref)
                        scope = plan.scope
                        self.policy.authorize_scope(identity, tool, plan.scope)
                        scope_authorized = True
                        step_attempted = False
                        for step in plan.steps:
                            step_attempted = step_attempted or (
                                await self.database.step_status(
                                    identity.name, operation_id, step.name
                                )
                                in {"attempting", "written", "unknown", "succeeded"}
                            )
                        if (
                            not step_attempted
                            and plan.already_satisfied is None
                            and plan.precheck is not None
                        ):
                            await plan.precheck()
                except Exception:
                    unknown = _unknown_error()
                    if plan is not None and scope_authorized:
                        with contextlib.suppress(Exception):
                            async with asyncio.timeout_at(replay_deadline):
                                unknown = await _unknown_for_last_step(
                                    self.database,
                                    identity,
                                    self.policy,
                                    tool,
                                    operation_id,
                                    plan,
                                )
                    audit_saved = await self._audit_before_deadline(
                        replay_deadline,
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        "unknown",
                        unknown,
                        started,
                        scope,
                        audit_key=invocation_audit_key,
                    )
                    result = ToolResult.failure(unknown, operation_id, stored_warnings)
                    return (
                        _with_audit_warning(result, pending=audit_saved is None)
                        if audit_saved is not True
                        else result
                    )
            else:
                ref = operation_ref(identity, operation_id, await self.database.reference_secret())
                plan = await prepare(identity, ref)
                scope = plan.scope
                self.policy.authorize_scope(identity, tool, plan.scope)
                if plan.already_satisfied is None and plan.precheck is not None:
                    await plan.precheck()
            if plan is None:
                raise AppError(ErrorCode.INTERNAL, "The operation plan is unavailable.")

            owned = self._reserve_and_complete(
                identity,
                tool,
                operation_id,
                payload_hash,
                plan,
                started,
                replay_deadline if attempted_before_prepare else None,
                invocation_audit_key,
            )
            task_lease: GenerationLease | None = None
            task_context = contextvars.Context()
            if self.runtime is not None:
                task_context, task_lease = self.runtime.task_context(identity.name)

            async def run_owned() -> ToolResult:
                try:
                    return await owned
                finally:
                    if task_lease is not None:
                        await task_lease.release()

            task = asyncio.create_task(run_owned(), context=task_context)
            owned_task = task
            self._owned.add(task)
            task.add_done_callback(self._observe_owned)
            task.add_done_callback(lambda _task: self._release_identity(identity))
            admitted = False
            if attempted_before_prepare:
                try:
                    async with asyncio.timeout_at(replay_deadline):
                        return await asyncio.shield(task)
                except TimeoutError:
                    unknown = _unknown_error()
                    audit_saved = await self._audit_before_deadline(
                        replay_deadline,
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        "unknown",
                        unknown,
                        started,
                        scope,
                        audit_key=invocation_audit_key,
                    )
                    result = ToolResult.failure(unknown, operation_id, stored_warnings)
                    return (
                        _with_audit_warning(result, pending=audit_saved is None)
                        if audit_saved is not True
                        else result
                    )
            return await asyncio.shield(task)
        except AppError as exc:
            if identity is None or payload_hash is None:
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "denied",
                    exc,
                    started,
                    scope,
                    audit_key=invocation_audit_key,
                )
            else:
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    _audit_outcome(exc),
                    exc,
                    started,
                    scope,
                    audit_key=invocation_audit_key,
                )
            if not audit_saved:
                exc = _audit_failure_error()
            return ToolResult.failure(exc, operation_id, stored_warnings)
        except (TypeError, ValueError):
            error = AppError(ErrorCode.INVALID_INPUT, "Payload must contain JSON values only.")
            audit_saved = await self._audit_later(
                identity,
                tool,
                operation_id,
                None,
                "failed",
                error,
                started,
                scope,
                audit_key=invocation_audit_key,
            )
            if not audit_saved:
                error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        except Exception:
            error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            audit_saved = await self._audit_later(
                identity,
                tool,
                operation_id,
                payload_hash,
                "failed",
                error,
                started,
                scope,
                audit_key=invocation_audit_key,
            )
            if not audit_saved:
                error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        except asyncio.CancelledError:
            if owned_task is None:
                audit_task = asyncio.create_task(
                    self._audit_later(
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        "failed",
                        AppError(ErrorCode.INTERNAL, "The operation could not be completed."),
                        started,
                        scope,
                        audit_key=invocation_audit_key,
                    ),
                    context=contextvars.Context(),
                )
                self._audits.add(audit_task)
                audit_task.add_done_callback(self._audits.discard)
            raise
        finally:
            if admitted and identity is not None:
                self._release_identity(identity)
            if runtime_tokens is not None and self.runtime is not None:
                await self.runtime.end_operation(runtime_tokens)

    def _admit_identity(self, identity: Identity) -> None:
        now = time.monotonic()
        starts = self._identity_starts.setdefault(identity.name, deque())
        while starts and starts[0] <= now - _IDENTITY_RATE_WINDOW_SECONDS:
            starts.popleft()
        active = self._identity_calls.get(identity.name, 0)
        if active >= 8 or len(starts) >= 120:
            raise AppError(ErrorCode.RATE_LIMITED, "Too many requests; retry later.", True)
        starts.append(now)
        self._identity_calls[identity.name] = active + 1

    def _release_identity(self, identity: Identity) -> None:
        active = self._identity_calls.get(identity.name, 0)
        if active <= 1:
            self._identity_calls.pop(identity.name, None)
        else:
            self._identity_calls[identity.name] = active - 1

    async def audit_refusal(
        self, identity: Identity | None, tool: ToolName, error: AppError, started: float
    ) -> bool:
        return await self._audit_later(
            identity, tool, None, None, _audit_outcome(error), error, started
        )

    async def _audit_before_deadline(
        self,
        deadline: float,
        identity: Identity | None,
        tool: ToolName,
        op_id: str | None,
        payload_hash: str | None,
        outcome: str,
        error: AppError | None,
        started: float,
        scope: Scope | None,
        *,
        audit_key: str | None = None,
    ) -> bool | None:
        task = asyncio.create_task(
            self._audit_later(
                identity,
                tool,
                op_id,
                payload_hash,
                outcome,
                error,
                started,
                scope,
                audit_key=audit_key,
            ),
            context=contextvars.Context(),
        )
        self._audits.add(task)
        task.add_done_callback(self._audits.discard)
        try:
            async with asyncio.timeout_at(deadline):
                return await asyncio.shield(task)
        except TimeoutError:
            # The audit remains tracked; the caller still gets the bounded safe result.
            return None

    async def _reserve_and_complete(
        self,
        identity: Identity,
        tool: ToolName,
        operation_id: str,
        payload_hash: str,
        plan: Plan,
        started: float,
        deadline: float | None = None,
        audit_key: str | None = None,
    ) -> ToolResult:
        audit = _audit_fields(
            identity,
            tool,
            operation_id,
            payload_hash,
            "pending",
            None,
            started,
            plan.scope,
            audit_key=audit_key,
        )
        async with self._lifecycle_lock:
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                unknown = _unknown_error()
                return ToolResult.failure(unknown, operation_id)
            if self._closing:
                error = AppError(
                    ErrorCode.OPERATION_IN_PROGRESS,
                    "The operation runner is shutting down; retry this operation later.",
                    retryable=True,
                )
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "failed",
                    error,
                    started,
                    plan.scope,
                    audit_key=audit_key,
                )
                return ToolResult.failure(
                    error if audit_saved else _audit_failure_error(), operation_id
                )
            acquired, previous, audit_id = await self.database.reserve(
                identity.name,
                operation_id,
                tool.value,
                payload_hash,
                _scope_dict(plan.scope),
                audit,
            )
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            unknown = _unknown_error()
            if acquired == "acquired" and audit_id is not None:
                with contextlib.suppress(Exception):
                    await self.database.set_status(identity.name, operation_id, "unknown")
                audit_saved = await self._finish_reserved_audit(
                    audit_id,
                    "unknown",
                    unknown,
                    plan.scope,
                    None,
                    started,
                    plan.entity_type,
                    identity=identity,
                    tool=tool,
                    operation_id=operation_id,
                )
                if not audit_saved:
                    unknown = AppError(
                        ErrorCode.OUTCOME_UNKNOWN,
                        f"{unknown.message} {WARNING_AUDIT_FAILED}",
                        retryable=False,
                    )
            return ToolResult.failure(unknown, operation_id)
        if self._closing:
            error = AppError(
                ErrorCode.OPERATION_IN_PROGRESS,
                "The operation runner is shutting down; retry this operation later.",
                retryable=True,
            )
            if acquired == "acquired" and audit_id is not None:
                with contextlib.suppress(Exception):
                    await self.database.set_status(identity.name, operation_id, "unknown")
                audit_saved = await self._finish_reserved_audit(
                    audit_id,
                    "unknown",
                    error,
                    plan.scope,
                    None,
                    started,
                    plan.entity_type,
                    identity=identity,
                    tool=tool,
                    operation_id=operation_id,
                )
                result = ToolResult.failure(error, operation_id)
                if not audit_saved:
                    result = _with_audit_warning(result)
                return result
            else:
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "failed",
                    error,
                    started,
                    plan.scope,
                    audit_key=audit_key,
                )
                if not audit_saved:
                    error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        if acquired == "busy":
            error = AppError(
                ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
            )
            audit_saved = await self._audit_later(
                identity,
                tool,
                operation_id,
                payload_hash,
                "failed",
                error,
                started,
                plan.scope,
                audit_key=audit_key,
            )
            if not audit_saved:
                error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        if acquired == "mismatch":
            error = AppError(
                ErrorCode.OPERATION_MISMATCH,
                "This operation ID was used with different input.",
            )
            audit_saved = await self._audit_later(
                identity,
                tool,
                operation_id,
                payload_hash,
                "failed",
                error,
                started,
                plan.scope,
                audit_key=audit_key,
            )
            if not audit_saved:
                error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        if acquired == "existing" and previous is not None:
            if previous["status"] == "succeeded":
                self.policy.authorize_scope(identity, tool, _scope_from_record(previous))
                replay = self._replay(previous, operation_id)
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "succeeded",
                    None,
                    started,
                    _scope_from_record(previous),
                    replay.entity_id,
                    audit_key=audit_key,
                )
                if not audit_saved:
                    replay = _with_audit_warning(replay)
                return replay
            if previous["status"] == "pending":
                error = AppError(
                    ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
                )
                audit_saved = await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "failed",
                    error,
                    started,
                    plan.scope,
                    audit_key=audit_key,
                )
                if not audit_saved:
                    error = _audit_failure_error()
                return ToolResult.failure(error, operation_id)
            error = AppError(ErrorCode.INTERNAL, "The operation state changed unexpectedly.")
            audit_saved = await self._audit_later(
                identity,
                tool,
                operation_id,
                payload_hash,
                "failed",
                error,
                started,
                plan.scope,
                audit_key=audit_key,
            )
            if not audit_saved:
                error = _audit_failure_error()
            return ToolResult.failure(error, operation_id)
        if audit_id is None:
            await self.database.set_status(identity.name, operation_id, "unknown")
            return ToolResult.failure(
                _audit_failure_error(),
                operation_id,
            )
        audit_status: list[bool] = []
        try:
            if deadline is None:
                result = await self._complete_reserved(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    plan,
                    previous,
                    audit_id,
                    started,
                    audit_status,
                )
            else:
                async with asyncio.timeout_at(deadline):
                    result = await self._complete_reserved(
                        identity,
                        tool,
                        operation_id,
                        payload_hash,
                        plan,
                        previous,
                        audit_id,
                        started,
                        audit_status,
                    )
            if audit_status and not audit_status[0]:
                result = _with_audit_warning(result)
            return result
        except BaseException:
            # Reservation is durable. Any unexpected failure from here may follow a POST.
            return ToolResult.failure(
                AppError(
                    ErrorCode.OUTCOME_UNKNOWN,
                    "The write outcome is unknown. Do not retry with a new operation ID; "
                    "reconcile this operation.",
                ),
                operation_id,
            )

    async def _complete_reserved(
        self,
        identity: Identity,
        tool: ToolName,
        operation_id: str,
        payload_hash: str,
        plan: Plan,
        previous: dict[str, Any] | None,
        audit_id: int,
        started: float,
        audit_status: list[bool],
    ) -> ToolResult:
        verification = Verification.VERIFIED
        final: VerifiedEntity | None = plan.already_satisfied
        final_entity_id: int | None = None
        status = "succeeded"
        error: AppError | None = None
        # The entity of the LAST step once its write is confirmed, else None. An error after
        # that can only be about recording it, so ok=True (pending) is truthful, and only
        # this entity may be returned. An error with an earlier step confirmed leaves later
        # steps unknown, which is never ok, and an earlier step's entity is never used.
        confirmed: VerifiedEntity | None = None
        warnings: tuple[str, ...] = ()
        try:
            if plan.already_satisfied is not None:
                verification = Verification.NOT_APPLICABLE
                warnings = _clean(plan.already_satisfied.warnings)
            elif plan.already_satisfied is None:
                for step in plan.steps:
                    step_state = await self.database.step_status(
                        identity.name, operation_id, step.name
                    )
                    if step_state == "succeeded":
                        final = await _stored_step_entity(
                            self.database,
                            identity,
                            self.policy,
                            tool,
                            operation_id,
                            step.name,
                        )
                        if final is not None:
                            warnings = _clean((*warnings, *final.warnings))
                            if not final.verified:
                                verification = Verification.PENDING
                        continue
                    if step_state in {"unknown", "attempting", "written"}:
                        try:
                            found = await step.reconcile()
                        except AppError as exc:
                            if exc.code is ErrorCode.CONFLICT:
                                raise AppError(
                                    ErrorCode.OUTCOME_UNKNOWN,
                                    "Several candidates match; human review is required. "
                                    "Do not retry with a new operation ID.",
                                ) from None
                            raise await _unknown_after(
                                self.database, identity, self.policy, tool, operation_id
                            ) from None
                        except Exception:
                            found = None
                        if found is None:
                            raise await _unknown_after(
                                self.database, identity, self.policy, tool, operation_id
                            )
                        final = found
                        confirmed = found if step is plan.steps[-1] else None
                        warnings = _clean((*warnings, *found.warnings))
                        if not found.verified:
                            verification = Verification.PENDING
                        await self.database.set_step(
                            identity.name,
                            operation_id,
                            step.name,
                            "succeeded",
                            found.entity_id,
                            found.data,
                            project_id=found.entity_id if tool is ToolName.CREATE_PROJECT else None,
                            verified=found.verified,
                            warnings=_clean(found.warnings),
                        )
                        continue
                    # No row or an explicit upstream rejection has no known side effect.
                    try:
                        await self.database.set_step(
                            identity.name, operation_id, step.name, "attempting"
                        )
                    except Exception:
                        try:
                            marker_status = await self.database.step_status(
                                identity.name, operation_id, step.name
                            )
                        except Exception:
                            marker_status = None
                            marker_readable = False
                        else:
                            marker_readable = True
                        marker_may_have_committed = marker_status in {
                            "attempting",
                            "written",
                            "unknown",
                            "succeeded",
                        }
                        if marker_readable and not marker_may_have_committed:
                            raise AppError(
                                ErrorCode.INTERNAL,
                                "The write attempt marker was not saved; retry safely with the "
                                "same operation ID.",
                                retryable=True,
                            ) from None
                        with contextlib.suppress(Exception):
                            await self.database.set_status(identity.name, operation_id, "unknown")
                        raise _unknown_error() from None
                    try:
                        written = await self.api.write(step.endpoint, step.body)
                    except UpstreamRejected as exc:
                        await self.database.set_step(
                            identity.name, operation_id, step.name, "failed"
                        )
                        await self.database.set_status(
                            identity.name,
                            operation_id,
                            "failed",
                            error_code=exc.code.value,
                            error_message=exc.message,
                            retryable=int(exc.retryable),
                            warnings_json=_dump_warnings(warnings),
                        )
                        raise
                    except UpstreamUncertain as exc:
                        with contextlib.suppress(Exception):
                            await self.database.set_step(
                                identity.name, operation_id, step.name, "unknown"
                            )
                        with contextlib.suppress(Exception):
                            await self.database.set_status(identity.name, operation_id, "unknown")
                        raise await _unknown_after(
                            self.database, identity, self.policy, tool, operation_id
                        ) from exc
                    except BaseException:
                        with contextlib.suppress(Exception):
                            await self.database.set_step(
                                identity.name, operation_id, step.name, "unknown"
                            )
                        with contextlib.suppress(Exception):
                            await self.database.set_status(identity.name, operation_id, "unknown")
                        raise _unknown_error() from None

                    is_last = step is plan.steps[-1]
                    inserted_id = written.insert_id
                    result_id = inserted_id or _result_entity_id(step.body)
                    hinted = VerifiedEntity(result_id, {}) if result_id is not None else None
                    confirmed = hinted if is_last else None
                    try:
                        await self.database.set_step(
                            identity.name,
                            operation_id,
                            step.name,
                            "written",
                            result_id,
                            {},
                            project_id=inserted_id
                            if tool is ToolName.CREATE_PROJECT and inserted_id
                            else None,
                            verified=False,
                        )
                    except Exception:
                        verification = Verification.PENDING
                        final = VerifiedEntity(result_id, {}) if result_id else None
                        raise _unknown_error(final, step.name) from None
                    step_warnings: tuple[str, ...]
                    try:
                        final = await step.verify(written)
                    except Exception:
                        # Any failure to re-read: the write is confirmed and never repeated.
                        final = hinted
                        step_verified = False
                        step_warnings = (WARNING_UNREAD,)
                    else:
                        step_verified = final.verified
                        step_warnings = _clean(final.warnings)
                    confirmed = final if is_last else None
                    warnings = _clean((*warnings, *step_warnings))
                    if not step_verified:
                        verification = Verification.PENDING
                    if final is not None:
                        try:
                            await self.database.set_step(
                                identity.name,
                                operation_id,
                                step.name,
                                "succeeded",
                                final.entity_id,
                                final.data,
                                verified=step_verified,
                                warnings=step_warnings,
                            )
                        except Exception:
                            verification = Verification.PENDING
                            raise _unknown_error(final, step.name) from None
            if final is None:
                raise AppError(ErrorCode.OUTCOME_UNKNOWN, "The write outcome remains unknown.")
            final_entity_id = final.entity_id
            try:
                await self.database.set_status(
                    identity.name,
                    operation_id,
                    "succeeded",
                    result_json=json.dumps(final.data, sort_keys=True, separators=(",", ":")),
                    entity_type=plan.entity_type,
                    entity_id=final.entity_id,
                    verification=verification.value,
                    warnings_json=_dump_warnings(warnings),
                )
            except Exception:
                verification = Verification.PENDING
                raise _unknown_error(final, plan.steps[-1].name if plan.steps else None) from None
            return ToolResult(
                ok=True,
                operation_id=operation_id,
                entity_type=plan.entity_type,
                entity_id=final.entity_id,
                data=final.data,
                verification=verification,
                warnings=warnings,
            )
        except AppError as exc:
            error = exc
            status = "unknown" if exc.code is ErrorCode.OUTCOME_UNKNOWN else "failed"
            with contextlib.suppress(Exception):
                await self.database.set_status(
                    identity.name,
                    operation_id,
                    status,
                    error_code=exc.code.value,
                    error_message=exc.message,
                    retryable=int(exc.retryable),
                    warnings_json=_dump_warnings(warnings),
                )
            if status == "unknown" and confirmed is not None:
                known: VerifiedEntity = confirmed
                if verification is Verification.PENDING:
                    final_entity_id = known.entity_id
                    return ToolResult(
                        ok=True,
                        operation_id=operation_id,
                        entity_type=plan.entity_type,
                        entity_id=known.entity_id,
                        data=known.data,
                        verification=Verification.PENDING,
                        warnings=_clean((*warnings, *known.warnings, WARNING_UNRECORDED)),
                    )
            return ToolResult.failure(exc, operation_id, warnings)
        except BaseException:
            status = "unknown"
            with contextlib.suppress(Exception):
                await self.database.set_status(identity.name, operation_id, status)
            if confirmed is not None:
                final_entity_id = confirmed.entity_id
                return ToolResult(
                    ok=True,
                    operation_id=operation_id,
                    entity_type=plan.entity_type,
                    entity_id=confirmed.entity_id,
                    data=confirmed.data,
                    verification=Verification.PENDING,
                    warnings=_clean((*warnings, *confirmed.warnings, WARNING_UNRECORDED)),
                )
            error = await _unknown_after(self.database, identity, self.policy, tool, operation_id)
            return ToolResult.failure(error, operation_id, warnings)
        finally:
            # The initial attempt audit was committed atomically with reservation.
            # This outcome entry is best effort and carries identifiers only.
            audit_status.append(
                await self._finish_reserved_audit(
                    audit_id,
                    status,
                    error,
                    plan.scope,
                    final_entity_id,
                    started,
                    plan.entity_type,
                    identity=identity,
                    tool=tool,
                    operation_id=operation_id,
                )
            )

    def _replay(self, row: dict[str, Any], operation_id: str) -> ToolResult:
        warnings = load_warnings(row.get("warnings_json"))
        if row.get("result_json") is None:
            warnings = _clean((*warnings, WARNING_EXPIRED))
        return ToolResult(
            ok=True,
            operation_id=operation_id,
            entity_type=row["entity_type"],
            entity_id=row["entity_id"],
            data=json.loads(row["result_json"] or "{}"),
            verification=Verification(row["verification"] or "pending"),
            warnings=warnings,
        )

    async def _audit_later(
        self,
        identity: Identity | None,
        tool: ToolName,
        op_id: str | None,
        payload_hash: str | None,
        outcome: str,
        error: AppError | None,
        started: float,
        scope: Scope | None = None,
        entity_id: int | None = None,
        audit_key: str | None = None,
    ) -> bool:
        fields = _audit_fields(
            identity,
            tool,
            op_id,
            payload_hash,
            outcome,
            error,
            started,
            scope,
            entity_id,
            audit_key,
        )
        _log_call("tool.call", fields)
        for attempt in range(3):
            try:
                await self.database.audit_call(**fields)
                return True
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(0.05 * (attempt + 1))
        # The line above already went out, which is the point of logging before the write:
        # when the audit table is the thing that failed, the log is the only record left.
        _log_call("audit.persist_failed", fields, level=logging.ERROR)
        return False

    async def _audit_owned(self, *args: Any, **kwargs: Any) -> None:
        task = asyncio.create_task(
            self._audit_later(*args, **kwargs), context=contextvars.Context()
        )
        self._audits.add(task)
        task.add_done_callback(self._audits.discard)
        await asyncio.shield(task)

    async def _finish_reserved_audit(
        self,
        audit_id: int,
        outcome: str,
        error: AppError | None,
        scope: Scope | None,
        entity_id: int | None,
        started: float,
        entity_type: str | None = None,
        *,
        identity: Identity | None = None,
        tool: ToolName | None = None,
        operation_id: str | None = None,
    ) -> bool:
        # 1.12. The identity, tool and operation are passed in only so the structured log
        # line can name them. The reserved audit row already holds them; this method
        # updates that row by id and does not need to know them to do its job.
        _log_call(
            "tool.call",
            {
                "identity": identity.name if identity else None,
                "agent_id": identity.agent_id if identity else None,
                "tool": tool.value if tool else None,
                "operation_id": operation_id,
                "correlation_id": operation_id,
                "outcome": outcome,
                "error_code": error.code.value if error else None,
                "client_id": scope.client_id if scope else None,
                "project_id": scope.project_id if scope else None,
                "ticket_id": scope.ticket_id if scope else None,
                "entity_id": entity_id,
                "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
            },
        )
        try:
            await self.database.finish_audit(
                audit_id,
                outcome=outcome,
                error_code=error.code.value if error else None,
                client_id=scope.client_id if scope else None,
                project_id=(
                    scope.project_id
                    if scope and scope.project_id is not None
                    else entity_id
                    if entity_type == "project"
                    else None
                ),
                ticket_id=scope.ticket_id if scope else None,
                entity_id=entity_id,
                duration_ms=max(0, int((time.monotonic() - started) * 1000)),
            )
            return True
        except Exception:
            _LOG.error("MCP audit persistence failed.")
            return False

    async def shutdown(self) -> None:
        """Wait for accepted operations; leave unfinished operations recoverable."""
        self._closing = True
        deadline = asyncio.get_running_loop().time() + self.shutdown_timeout
        owned = set(self._owned)
        pending: set[asyncio.Task[ToolResult]] = set()
        if owned:
            _, pending = await asyncio.wait(
                owned, timeout=max(0.0, deadline - asyncio.get_running_loop().time())
            )
        for task in pending:
            task.cancel()
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        if pending and remaining:
            # Any cleanup grace is part of the shutdown deadline.
            await asyncio.wait(pending, timeout=remaining)
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        if self._audits and remaining:
            await asyncio.wait(self._audits, timeout=remaining)

    def _observe_owned(self, task: asyncio.Task[ToolResult]) -> None:
        self._owned.discard(task)
        with contextlib.suppress(BaseException):
            task.exception()


_FIXED_WARNINGS = frozenset(
    {WARNING_UNREAD, WARNING_UNRECORDED, WARNING_AUDIT_FAILED, WARNING_AUDIT_PENDING}
)


def _clean(items: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Normalise warnings: drop empties, truncate by length, remove repeats, keep order.

    At most ``MAX_WARNINGS`` are kept, but the runner's own fixed warnings always are: the
    others give way to them (the earliest others are kept), so a pending result never
    loses the notice that says why it is pending.

    Only the length is limited here. That a warning carries no ITFlow text, argument value
    or secret is the responsibility of the code that produces it.
    """
    kept: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        if len(text) > MAX_WARNING_LENGTH:
            text = text[: MAX_WARNING_LENGTH - 3] + "..."
        if text not in kept:
            kept.append(text)
    if len(kept) <= MAX_WARNINGS:
        return tuple(kept)
    room = MAX_WARNINGS - sum(1 for text in kept if text in _FIXED_WARNINGS)
    result: list[str] = []
    for text in kept:
        if text in _FIXED_WARNINGS:
            result.append(text)
        elif room > 0:
            result.append(text)
            room -= 1
    return tuple(result)


def _dump_warnings(warnings: tuple[str, ...]) -> str | None:
    return json.dumps(list(warnings)) if warnings else None


def _payload_hash(tool: ToolName, payload: Mapping[str, Any]) -> str:
    _validate_json(payload)
    encoded = json.dumps(
        {"tool": tool.value, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_json(value: Any) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not (-float("inf") < value < float("inf")):
            raise ValueError("Non-finite values are not JSON.")
        return
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings.")
        for child in value.values():
            _validate_json(child)
        return
    if isinstance(value, list):
        for child in value:
            _validate_json(child)
        return
    raise TypeError("Value is not JSON.")


def _scope_dict(scope: Scope) -> dict[str, int | bool | None]:
    return {
        "client_id": scope.client_id,
        "project_id": scope.project_id,
        "ticket_id": scope.ticket_id,
        "global_scope": scope.global_scope,
    }


def _scope_from_record(row: dict[str, Any]) -> Scope:
    raw_global = row.get("global_scope", 0)
    if isinstance(raw_global, bool):
        global_scope = raw_global
    elif isinstance(raw_global, int) and raw_global in {0, 1}:
        global_scope = bool(raw_global)
    else:
        raise AppError(ErrorCode.INTERNAL, "Stored operation scope is invalid.")
    return Scope(
        client_id=int(row["client_id"]),
        project_id=row["project_id"],
        ticket_id=row["ticket_id"],
        global_scope=global_scope,
    )


def _result_entity_id(body: Mapping[str, Any]) -> int | None:
    for key in ("project_id", "ticket_id", "task_id", "document_id"):
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            return int(value)
    return None


def _stored_error(row: dict[str, Any]) -> AppError:
    try:
        code = ErrorCode(row["error_code"])
    except (ValueError, TypeError):
        code = ErrorCode.INTERNAL
    return AppError(code, row["error_message"] or "The operation failed.", bool(row["retryable"]))


def _log_call(event: str, fields: Mapping[str, Any], *, level: int = logging.INFO) -> None:
    """Emit one structured line for a call, from the very dict the audit row stores (1.12).

    This is the only place a per-call log line is produced, and it reads the audit dict
    rather than re-deriving anything. A log and an audit table that are filled from two
    places drift, and then an operator holds two numbers and no truth.

    The allowlist is applied here as well as in the formatter. Belt and braces on purpose:
    in text mode there is no formatter to filter anything, and a line that is safe in one
    mode and not the other is worse than no line.

    Nothing is logged about *what* was written -- ``payload_hash`` stands in for the
    payload and ``error_code`` for the message, exactly as in the audit row (D-41).
    """
    _CALL_LOG.log(level, event, extra={"fields": {**allowed_fields(fields), "event": event}})


def _audit_fields(
    identity: Identity | None,
    tool: ToolName,
    op_id: str | None,
    payload_hash: str | None,
    outcome: str,
    error: AppError | None,
    started: float,
    scope: Scope | None = None,
    entity_id: int | None = None,
    audit_key: str | None = None,
) -> dict[str, Any]:
    return {
        "timestamp": datetime_now(),
        "identity": identity.name if identity else "unauthenticated",
        "tool": tool.value,
        "operation_id": op_id,
        "payload_hash": payload_hash,
        "client_id": scope.client_id if scope else None,
        "project_id": scope.project_id if scope else None,
        "ticket_id": scope.ticket_id if scope else None,
        "entity_id": entity_id,
        "outcome": outcome,
        "error_code": error.code.value if error else None,
        # I13. This used to be ``op_id or uuid4()``, which made the name a lie for every
        # read: a fresh random value correlates nothing with anything. What the column
        # really holds is the operation a call belongs to, which **does** correlate --
        # every attempt and every idempotent replay of one mutation shares it. A read has
        # no operation, so the honest value is NULL rather than a number that looks like
        # a link and is not one.
        #
        # The column keeps its stored name on purpose. Renaming it would need a migration
        # that an older version cannot read, and rollback between 1.5 and later versions
        # is a safety net that works today (measured on 2026-12-13); breaking the audit
        # grid of 1.6.1 to improve a label is a bad trade. Correlating a whole agent
        # *session* is a different and bigger feature, and it needs an owner decision.
        "correlation_id": op_id,
        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
        "audit_key": audit_key or uuid.uuid4().hex,
        # Both go in: the name is what a human reads in the grid, the agent id is what
        # survives a rename. An identity imported from TOML and never enrolled has no
        # agent id, and the row says so with NULL instead of guessing.
        "agent_id": identity.agent_id if identity else None,
    }


def datetime_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _audit_outcome(error: AppError) -> str:
    if error.code in {ErrorCode.UNAUTHENTICATED, ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND}:
        return "denied"
    return "failed"


def _audit_failure_error() -> AppError:
    return AppError(ErrorCode.INTERNAL, AUDIT_FAILURE_MESSAGE)


def _with_audit_warning(result: ToolResult, *, pending: bool = False) -> ToolResult:
    warning = WARNING_AUDIT_PENDING if pending else WARNING_AUDIT_FAILED
    return result.model_copy(update={"warnings": _clean((*result.warnings, warning))})


async def _stored_step_entity(
    database: Database,
    identity: Identity,
    policy: Policy,
    tool: ToolName,
    op_id: str,
    name: str,
) -> VerifiedEntity | None:
    operation = await database.lookup(identity.name, op_id)
    row = await database.step_result(identity.name, op_id, name)
    if row is None:
        return None
    if operation is None:
        raise _unknown_error()
    saved_scope = _scope_from_record(operation)
    entity_scope = _stored_entity_scope(
        row.get("data") or {}, saved_scope, row.get("entity_id"), tool
    )
    try:
        policy.authorize_scope(identity, tool, saved_scope)
        policy.authorize_scope(identity, tool, entity_scope)
    except AppError:
        # Preserve the operation's unknown state without disclosing its stored entity.
        raise _unknown_error() from None
    return VerifiedEntity(
        int(row["entity_id"] or 0),
        row["data"] or {},
        verified=row["verified"],
        warnings=row["warnings"],
    )


async def _unknown_after(
    database: Database,
    identity: Identity,
    policy: Policy,
    tool: ToolName,
    op_id: str,
) -> AppError:
    """An ``outcome_unknown`` error that names the latest written entity and its step."""
    operation = await database.lookup(identity.name, op_id)
    row = await database.last_step_result(identity.name, op_id)
    if row is None or not row["entity_id"]:
        return _unknown_error()
    if operation is None:
        return _unknown_error()
    saved_scope = _scope_from_record(operation)
    entity_scope = _stored_entity_scope(
        row.get("data") or {}, saved_scope, row.get("entity_id"), tool
    )
    try:
        policy.authorize_scope(identity, tool, saved_scope)
        policy.authorize_scope(identity, tool, entity_scope)
    except AppError:
        return _unknown_error()
    return _unknown_error(VerifiedEntity(int(row["entity_id"]), {}), row["step_name"])


async def _unknown_for_last_step(
    database: Database,
    identity: Identity,
    policy: Policy,
    tool: ToolName,
    op_id: str,
    plan: Plan,
) -> AppError:
    """Expose a known ID during failed replay preparation only for the plan's final step."""
    if not plan.steps:
        return _unknown_error()
    operation = await database.lookup(identity.name, op_id)
    row = await database.last_step_result(identity.name, op_id)
    if row is None or row["step_name"] != plan.steps[-1].name or not row["entity_id"]:
        return _unknown_error()
    if operation is None:
        return _unknown_error()
    saved_scope = _scope_from_record(operation)
    entity_scope = _stored_entity_scope(
        row.get("data") or {}, saved_scope, row.get("entity_id"), tool
    )
    try:
        policy.authorize_scope(identity, tool, saved_scope)
        policy.authorize_scope(identity, tool, entity_scope)
    except AppError:
        return _unknown_error()
    return _unknown_error(VerifiedEntity(int(row["entity_id"]), {}), str(row["step_name"]))


def _stored_entity_scope(
    data: Mapping[str, Any], saved_scope: Scope, entity_id: Any, tool: ToolName
) -> Scope:
    """Reconstruct the scope of a stored entity without trusting the plan arguments."""
    client_id = data.get(
        "project_client_id",
        data.get(
            "ticket_client_id",
            data.get("document_client_id", data.get("client_id", saved_scope.client_id)),
        ),
    )
    if not isinstance(client_id, int) or isinstance(client_id, bool) or client_id < 0:
        client_id = saved_scope.client_id
    project_id = data.get("project_id", data.get("ticket_project_id", saved_scope.project_id))
    ticket_id = data.get(
        "ticket_id",
        data.get("ticket_reply_ticket_id", saved_scope.ticket_id),
    )
    if tool is ToolName.CREATE_PROJECT and project_id is None:
        project_id = entity_id
    if not isinstance(project_id, int) or isinstance(project_id, bool) or project_id <= 0:
        project_id = None if project_id is None else saved_scope.project_id
    if not isinstance(ticket_id, int) or isinstance(ticket_id, bool) or ticket_id <= 0:
        ticket_id = None if ticket_id is None else saved_scope.ticket_id
    return Scope(client_id=client_id, project_id=project_id, ticket_id=ticket_id)


def _unknown_error(entity: VerifiedEntity | None = None, step_name: str | None = None) -> AppError:
    """``outcome_unknown``. A known entity is always tied to the step it belongs to."""
    where = f" (step '{step_name}')" if step_name else ""
    suffix = f" Known entity ID: {entity.entity_id}{where}." if entity and entity.entity_id else ""
    return AppError(
        ErrorCode.OUTCOME_UNKNOWN,
        "The write outcome is unknown. Do not retry with a new operation ID; "
        "reconcile or review this operation." + suffix,
    )


Runner = OperationRunner
