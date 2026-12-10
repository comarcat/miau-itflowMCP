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
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from .models import Identity, Scope, ToolName, ToolResult, Verification
from .ports import (
    IdentityProvider,
    ITFlowApi,
    Plan,
    Policy,
    ReadKind,
    ReadOutcome,
    Step,
    VerifiedEntity,
)
from .storage import Database
from .text import operation_ref

_LOG = logging.getLogger(__name__)


class OperationRunner:
    """Execute calls with scope enforcement, idempotency, and minimal audit."""

    def __init__(
        self,
        identities: IdentityProvider,
        policy: Policy,
        api: ITFlowApi,
        database: Database,
        *,
        shutdown_timeout: float = 10.0,
    ) -> None:
        self.identities = identities
        self.policy = policy
        self.api = api
        self.database = database
        self.shutdown_timeout = shutdown_timeout
        self._owned: set[asyncio.Task[ToolResult]] = set()
        self._audits: set[asyncio.Task[None]] = set()

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        started = time.monotonic()
        identity: Identity | None = None
        error: AppError | None = None
        scope: Scope | None = None
        entity_id: int | None = None
        try:
            identity = self.identities.current()
            self.policy.authorize_tool(identity, tool)
            outcome = await call(identity)
            if outcome.kind is ReadKind.SINGLE:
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
                )
            elif outcome.kind is ReadKind.LISTING:
                if outcome.parent is not None:
                    scope = outcome.parent
                    self.policy.authorize_scope(identity, tool, outcome.parent)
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
                )
            elif tool is ToolName.ITFLOW_HEALTH:
                result = ToolResult(ok=True, entity_type=outcome.entity_type, data=outcome.data)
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
        try:
            identity = self.identities.current()
            self.policy.authorize_tool(identity, tool)
            payload_hash = _payload_hash(tool, payload)
            prior = await self.database.lookup(identity.name, operation_id)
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
                    )
                    return replay
                if state == "pending":
                    raise AppError(
                        ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
                    )
                if state == "failed" and not bool(prior["retryable"]):
                    raise _stored_error(prior)

            ref = operation_ref(identity, operation_id)
            plan = await prepare(identity, ref)
            scope = plan.scope
            self.policy.authorize_scope(identity, tool, plan.scope)
            step_attempted = False
            if prior is not None:
                for step in plan.steps:
                    step_attempted = step_attempted or (
                        await self.database.step_status(identity.name, operation_id, step.name)
                        in {"attempting", "written", "unknown", "succeeded", "failed"}
                    )
            if step_attempted or plan.already_satisfied is not None:
                # A previous write was attempted; do not rerun self-invalidating checks.
                pass
            elif plan.precheck is not None:
                await plan.precheck()

            task = asyncio.create_task(
                self._reserve_and_complete(
                    identity, tool, operation_id, payload_hash, plan, started
                ),
                context=contextvars.Context(),
            )
            owned_task = task
            self._owned.add(task)
            task.add_done_callback(self._observe_owned)
            return await asyncio.shield(task)
        except AppError as exc:
            if identity is None or payload_hash is None:
                await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "denied",
                    exc,
                    started,
                    scope,
                )
            else:
                await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    _audit_outcome(exc),
                    exc,
                    started,
                    scope,
                )
            return ToolResult.failure(exc, operation_id)
        except (TypeError, ValueError):
            error = AppError(ErrorCode.INVALID_INPUT, "Payload must contain JSON values only.")
            await self._audit_later(
                identity, tool, operation_id, None, "failed", error, started, scope
            )
            return ToolResult.failure(error, operation_id)
        except Exception:
            error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            await self._audit_later(
                identity, tool, operation_id, payload_hash, "failed", error, started, scope
            )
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
                    ),
                    context=contextvars.Context(),
                )
                self._audits.add(audit_task)
                audit_task.add_done_callback(self._audits.discard)
            raise

    async def _reserve_and_complete(
        self,
        identity: Identity,
        tool: ToolName,
        operation_id: str,
        payload_hash: str,
        plan: Plan,
        started: float,
    ) -> ToolResult:
        audit = _audit_fields(
            identity, tool, operation_id, payload_hash, "pending", None, started, plan.scope
        )
        acquired, previous, audit_id = await self.database.reserve(
            identity.name,
            operation_id,
            tool.value,
            payload_hash,
            _scope_dict(plan.scope),
            audit,
        )
        if acquired == "busy":
            error = AppError(
                ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
            )
            await self._audit_later(
                identity, tool, operation_id, payload_hash, "failed", error, started, plan.scope
            )
            return ToolResult.failure(error, operation_id)
        if acquired == "mismatch":
            error = AppError(
                ErrorCode.OPERATION_MISMATCH,
                "This operation ID was used with different input.",
            )
            await self._audit_later(
                identity, tool, operation_id, payload_hash, "failed", error, started, plan.scope
            )
            return ToolResult.failure(error, operation_id)
        if acquired == "existing" and previous is not None:
            if previous["status"] == "succeeded":
                self.policy.authorize_scope(identity, tool, _scope_from_record(previous))
                replay = self._replay(previous, operation_id)
                await self._audit_later(
                    identity,
                    tool,
                    operation_id,
                    payload_hash,
                    "succeeded",
                    None,
                    started,
                    _scope_from_record(previous),
                    replay.entity_id,
                )
                return replay
            if previous["status"] == "pending":
                error = AppError(
                    ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
                )
                await self._audit_later(
                    identity, tool, operation_id, payload_hash, "failed", error, started, plan.scope
                )
                return ToolResult.failure(error, operation_id)
            error = AppError(ErrorCode.INTERNAL, "The operation state changed unexpectedly.")
            await self._audit_later(
                identity, tool, operation_id, payload_hash, "failed", error, started, plan.scope
            )
            return ToolResult.failure(error, operation_id)
        if audit_id is None:
            await self.database.set_status(identity.name, operation_id, "unknown")
            return ToolResult.failure(
                AppError(ErrorCode.INTERNAL, "The operation reservation was not audited."),
                operation_id,
            )
        try:
            return await self._complete_reserved(
                identity, tool, operation_id, payload_hash, plan, previous, audit_id, started
            )
        except Exception:
            # _complete_reserved has persisted unknown and finalized the reservation audit.
            return ToolResult.failure(
                AppError(ErrorCode.INTERNAL, "The operation could not be completed."),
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
    ) -> ToolResult:
        verification = Verification.VERIFIED
        final: VerifiedEntity | None = plan.already_satisfied
        final_entity_id: int | None = None
        status = "succeeded"
        error: AppError | None = None
        try:
            if plan.already_satisfied is not None:
                verification = Verification.NOT_APPLICABLE
            elif previous is not None and previous["status"] == "unknown":
                final = await self._reconcile_unknown(identity, operation_id, plan, tool)
                if final is None:
                    raise AppError(ErrorCode.OUTCOME_UNKNOWN, "The write outcome remains unknown.")
                verification = Verification.VERIFIED
            elif plan.already_satisfied is None:
                for step in plan.steps:
                    step_state = await self.database.step_status(
                        identity.name, operation_id, step.name
                    )
                    if step_state == "succeeded":
                        final = await _stored_step_entity(
                            self.database, identity.name, operation_id, step.name
                        )
                        continue
                    if step_state in {"unknown", "attempting", "written"}:
                        found = await _reconcile_safely(step)
                        if found is None:
                            raise AppError(
                                ErrorCode.OUTCOME_UNKNOWN, "The write outcome remains unknown."
                            )
                        final = found
                        await self.database.set_step(
                            identity.name,
                            operation_id,
                            step.name,
                            "succeeded",
                            found.entity_id,
                            found.data,
                            project_id=found.entity_id if tool is ToolName.CREATE_PROJECT else None,
                        )
                        continue
                    await self.database.set_step(
                        identity.name, operation_id, step.name, "attempting"
                    )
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
                        )
                        raise
                    except UpstreamUncertain as exc:
                        await self.database.set_step(
                            identity.name, operation_id, step.name, "unknown"
                        )
                        await self.database.set_status(identity.name, operation_id, "unknown")
                        raise exc
                    except BaseException:
                        await self.database.set_step(
                            identity.name, operation_id, step.name, "unknown"
                        )
                        await self.database.set_status(identity.name, operation_id, "unknown")
                        raise

                    inserted_id = written.insert_id
                    result_id = inserted_id or _result_entity_id(step.body)
                    hinted = VerifiedEntity(result_id, {}) if result_id is not None else None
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
                    )
                    try:
                        final = await step.verify(written)
                    except AppError:
                        verification = Verification.PENDING
                        final = hinted
                    except Exception:
                        verification = Verification.PENDING
                        final = hinted
                    if final is not None:
                        await self.database.set_step(
                            identity.name,
                            operation_id,
                            step.name,
                            "succeeded",
                            final.entity_id,
                            final.data,
                        )
            if final is None:
                final = await _last_written_entity(self.database, identity.name, operation_id)
            if final is None:
                raise AppError(ErrorCode.OUTCOME_UNKNOWN, "The write outcome remains unknown.")
            final_entity_id = final.entity_id
            await self.database.set_status(
                identity.name,
                operation_id,
                "succeeded",
                result_json=json.dumps(final.data, sort_keys=True, separators=(",", ":")),
                entity_type=plan.entity_type,
                entity_id=final.entity_id,
                verification=verification.value,
            )
            return ToolResult(
                ok=True,
                operation_id=operation_id,
                entity_type=plan.entity_type,
                entity_id=final.entity_id,
                data=final.data,
                verification=verification,
            )
        except AppError as exc:
            error = exc
            status = "unknown" if exc.code is ErrorCode.OUTCOME_UNKNOWN else "failed"
            await self.database.set_status(
                identity.name,
                operation_id,
                status,
                error_code=exc.code.value,
                error_message=exc.message,
                retryable=int(exc.retryable),
            )
            return ToolResult.failure(exc, operation_id)
        except BaseException:
            status = "unknown"
            await self.database.set_status(identity.name, operation_id, status)
            raise
        finally:
            # The initial attempt audit was committed atomically with reservation.
            # This outcome entry is best effort and carries identifiers only.
            await self._finish_reserved_audit(
                audit_id,
                status,
                error,
                plan.scope,
                final_entity_id,
                started,
                plan.entity_type,
            )

    async def _reconcile_unknown(
        self, identity: Identity, operation_id: str, plan: Plan, tool: ToolName
    ) -> VerifiedEntity | None:
        final: VerifiedEntity | None = None
        for step in plan.steps:
            state = await self.database.step_status(identity.name, operation_id, step.name)
            if state == "succeeded":
                final = await _stored_step_entity(
                    self.database, identity.name, operation_id, step.name
                )
                continue
            if state in {"unknown", "attempting", "written"}:
                final = await _reconcile_safely(step)
                if final is None:
                    return None
                await self.database.set_step(
                    identity.name,
                    operation_id,
                    step.name,
                    "succeeded",
                    final.entity_id,
                    final.data,
                    project_id=final.entity_id if tool is ToolName.CREATE_PROJECT else None,
                )
            else:
                return None
        return final

    def _replay(self, row: dict[str, Any], operation_id: str) -> ToolResult:
        return ToolResult(
            ok=True,
            operation_id=operation_id,
            entity_type=row["entity_type"],
            entity_id=row["entity_id"],
            data=json.loads(row["result_json"] or "{}"),
            verification=Verification(row["verification"] or "pending"),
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
    ) -> None:
        fields = _audit_fields(
            identity, tool, op_id, payload_hash, outcome, error, started, scope, entity_id
        )
        try:
            await self.database.audit_call(**fields)
        except Exception:
            _LOG.error("MCP audit persistence failed.")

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
    ) -> None:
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
        except Exception:
            _LOG.error("MCP audit persistence failed.")

    async def shutdown(self) -> None:
        """Wait for accepted operations; leave unfinished operations recoverable."""
        if not self._owned:
            return
        _, pending = await asyncio.wait(self._owned, timeout=self.shutdown_timeout)
        for task in pending:
            task.cancel()
        if pending:
            # Cleanup has its own bounded grace; a hung SQLite worker is recovered on next start.
            await asyncio.wait(pending, timeout=min(1.0, self.shutdown_timeout))
        if self._audits:
            await asyncio.wait(self._audits, timeout=min(1.0, self.shutdown_timeout))

    def _observe_owned(self, task: asyncio.Task[ToolResult]) -> None:
        self._owned.discard(task)
        with contextlib.suppress(BaseException):
            task.exception()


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


def _scope_dict(scope: Scope) -> dict[str, int | None]:
    return {
        "client_id": scope.client_id,
        "project_id": scope.project_id,
        "ticket_id": scope.ticket_id,
    }


def _scope_from_record(row: dict[str, Any]) -> Scope:
    return Scope(
        client_id=int(row["client_id"]),
        project_id=row["project_id"],
        ticket_id=row["ticket_id"],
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
        "correlation_id": op_id or uuid.uuid4().hex,
        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
    }


def datetime_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


async def _reconcile_safely(step: Step) -> VerifiedEntity | None:
    try:
        return await step.reconcile()
    except Exception:
        return None


def _audit_outcome(error: AppError) -> str:
    if error.code in {ErrorCode.UNAUTHENTICATED, ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND}:
        return "denied"
    return "failed"


async def _stored_step_entity(
    database: Database, identity: str, op_id: str, name: str
) -> VerifiedEntity | None:
    row = await database.step_result(identity, op_id, name)
    if row is None:
        return None
    return VerifiedEntity(int(row["entity_id"] or 0), row["data"] or {})


async def _last_written_entity(
    database: Database, identity: str, op_id: str
) -> VerifiedEntity | None:
    row = await database.last_step_result(identity, op_id)
    if row is None:
        return None
    return VerifiedEntity(int(row["entity_id"] or 0), row["data"] or {})


Runner = OperationRunner
