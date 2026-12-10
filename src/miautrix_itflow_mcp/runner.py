"""Common read and idempotent mutation pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from .models import Identity, ToolName, ToolResult, Verification
from .ports import (
    IdentityProvider,
    ITFlowApi,
    Plan,
    Policy,
    ReadKind,
    ReadOutcome,
    VerifiedEntity,
)
from .storage import Database
from .text import operation_ref


class OperationRunner:
    """Authenticate, authorize, execute and audit tool calls."""

    def __init__(
        self, identities: IdentityProvider, policy: Policy, api: ITFlowApi, database: Database
    ) -> None:
        self.identities, self.policy, self.api, self.database = identities, policy, api, database

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        started = time.monotonic()
        identity: Identity | None = None
        outcome = "failed"
        error: AppError | None = None
        try:
            identity = self.identities.current()
            self.policy.authorize_tool(identity, tool)
            result = await call(identity)
            if result.kind is ReadKind.SINGLE:
                if result.scope is None or result.entity_id is None:
                    raise AppError(ErrorCode.INTERNAL, "The read result has no scope.")
                self.policy.authorize_scope(identity, tool, result.scope)
                response = ToolResult(
                    ok=True,
                    entity_type=result.entity_type,
                    entity_id=result.entity_id,
                    data=result.data,
                )
            elif result.kind is ReadKind.LISTING:
                if result.parent is not None:
                    self.policy.authorize_scope(identity, tool, result.parent)
                response = ToolResult(
                    ok=True,
                    entity_type=result.entity_type,
                    data={
                        "items": [
                            i.data for i in result.items if self.policy.allows(identity, i.scope)
                        ]
                    },
                )
            elif tool is ToolName.ITFLOW_HEALTH:
                response = ToolResult(ok=True, entity_type=result.entity_type, data=result.data)
            else:
                raise AppError(ErrorCode.INTERNAL, "An unscoped result is invalid for this tool.")
            outcome = "succeeded"
        except AppError as exc:
            error = exc
            response = ToolResult.failure(exc)
        except Exception:
            error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            response = ToolResult.failure(error)
        finally:
            await self._audit(identity, tool, None, None, outcome, error, started)
        return response

    async def mutate(
        self,
        tool: ToolName,
        operation_id: str,
        payload: Mapping[str, Any],
        prepare: Callable[[Identity, str], Awaitable[Plan]],
    ) -> ToolResult:
        started = time.monotonic()
        identity: Identity | None = None
        payload_hash = hashlib.sha256(
            json.dumps(
                {"tool": tool.value, "payload": payload},
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode()
        ).hexdigest()
        status = "failed"
        audit_error: AppError | None = None
        reserved = False
        post_succeeded = False
        try:
            identity = self.identities.current()
            self.policy.authorize_tool(identity, tool)
            ref = operation_ref(identity, operation_id)
            plan = await prepare(identity, ref)
            self.policy.authorize_scope(identity, tool, plan.scope)
            prior = await self.database.reserve(
                identity.name, operation_id, tool.value, payload_hash
            )
            if prior is not None:
                if prior["payload_hash"] != payload_hash:
                    raise AppError(
                        ErrorCode.OPERATION_MISMATCH,
                        "This operation ID was used with different input.",
                    )
                # Scope and role have just been re-authorized by prepare above.
                state = prior["status"]
                if state == "succeeded":
                    data = json.loads(prior["result_json"] or "{}")
                    status = "succeeded"
                    return ToolResult(
                        ok=True,
                        operation_id=operation_id,
                        entity_type=prior["entity_type"],
                        entity_id=prior["entity_id"],
                        data=data,
                        verification=Verification(prior["verification"] or "pending"),
                    )
                if state == "pending":
                    raise AppError(
                        ErrorCode.OPERATION_IN_PROGRESS, "This operation is already in progress."
                    )
                if state == "failed" and not bool(prior["retryable"]):
                    raise AppError(
                        ErrorCode(prior["error_code"]),
                        prior["error_message"] or "The operation failed.",
                    )
                reserved = True
                if state == "unknown":
                    for step in plan.steps:
                        if (
                            await self.database.step_status(identity.name, operation_id, step.name)
                            == "succeeded"
                        ):
                            continue
                        try:
                            found = await step.reconcile()
                        except AppError:
                            found = None
                        if found is not None:
                            await self.database.set_step(
                                identity.name,
                                operation_id,
                                step.name,
                                "succeeded",
                                found.entity_id,
                                found.data,
                            )
                    # Reconcile may have confirmed all steps; successful step records are skipped below.
            else:
                reserved = True
            if plan.already_satisfied is not None:
                final = plan.already_satisfied
                verification = Verification.NOT_APPLICABLE
            else:
                if not plan.steps:
                    raise AppError(ErrorCode.INTERNAL, "The operation plan has no steps.")
                final = None
                verification = Verification.VERIFIED
                for step in plan.steps:
                    previous = await self.database.step_status(
                        identity.name, operation_id, step.name
                    )
                    if previous == "succeeded":
                        continue
                    await self.database.set_step(identity.name, operation_id, step.name, "pending")
                    try:
                        write_result = await self.api.write(step.endpoint, step.body)
                        post_succeeded = True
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
                    except UpstreamUncertain:
                        await self.database.set_step(
                            identity.name, operation_id, step.name, "unknown"
                        )
                        await self.database.set_status(identity.name, operation_id, "unknown")
                        raise
                    try:
                        final = await step.verify(write_result)
                    except AppError:
                        verification = Verification.PENDING
                        final = None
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
                    # A previous successful step's safely filtered result is replayable.
                    final = await self._last_step_result(identity.name, operation_id)
                if final is None:
                    raise AppError(
                        ErrorCode.OUTCOME_UNKNOWN,
                        "The write completed but its result needs reconciliation.",
                    )
            # Persist success before reporting it. If this fails, force recoverable unknown.
            try:
                await self.database.set_status(
                    identity.name,
                    operation_id,
                    "succeeded",
                    result_json=json.dumps(final.data),
                    entity_type=plan.entity_type,
                    entity_id=final.entity_id,
                    verification=verification.value,
                )
            except BaseException:
                if post_succeeded:
                    try:
                        await asyncio.shield(
                            self.database.set_status(identity.name, operation_id, "unknown")
                        )
                    except BaseException:
                        pass
                raise
            if tool is ToolName.CREATE_PROJECT and final.entity_type == "project":
                await self.database.record_project(final.entity_id)
            status = "succeeded"
            return ToolResult(
                ok=True,
                operation_id=operation_id,
                entity_type=plan.entity_type,
                entity_id=final.entity_id,
                data=final.data,
                verification=verification,
            )
        except AppError as exc:
            audit_error = exc
            if reserved and exc.code is ErrorCode.OUTCOME_UNKNOWN:
                try:
                    await asyncio.shield(
                        self.database.set_status(identity.name, operation_id, "unknown")
                    )
                except BaseException:
                    pass
            elif reserved and status != "succeeded":
                try:
                    await self.database.set_status(
                        identity.name,
                        operation_id,
                        "failed",
                        error_code=exc.code.value,
                        error_message=exc.message,
                        retryable=int(exc.retryable),
                    )
                except BaseException:
                    pass
            return ToolResult.failure(exc, operation_id)
        except asyncio.CancelledError:
            if reserved:
                try:
                    await asyncio.shield(
                        self.database.set_status(identity.name, operation_id, "unknown")
                    )
                except BaseException:
                    pass
            raise
        except Exception:
            audit_error = AppError(ErrorCode.INTERNAL, "The operation could not be completed.")
            if reserved:
                try:
                    await asyncio.shield(
                        self.database.set_status(
                            identity.name,
                            operation_id,
                            "unknown" if post_succeeded else "failed",
                            error_code=ErrorCode.INTERNAL.value,
                            error_message=audit_error.message,
                        )
                    )
                except BaseException:
                    pass
            return ToolResult.failure(audit_error, operation_id)
        finally:
            await self._audit(
                identity, tool, operation_id, payload_hash, status, audit_error, started
            )

    async def _last_step_result(self, identity: str, op_id: str) -> VerifiedEntity | None:
        row = await self.database.last_step_result(identity, op_id)
        if row is None or row[1] is None:
            return None
        return VerifiedEntity(int(row[0]), json.loads(row[1]))

    async def _audit(
        self,
        identity: Identity | None,
        tool: ToolName,
        op_id: str | None,
        payload_hash: str | None,
        outcome: str,
        error: AppError | None,
        started: float,
    ) -> None:
        # Audit contains identifiers and fixed outcome codes only, never free text.
        try:
            await self.database.audit(
                identity=identity.name if identity else "unauthenticated",
                tool=tool.value,
                operation_id=op_id,
                payload_hash=payload_hash,
                outcome=outcome,
                error_code=error.code.value if error else None,
                duration_ms=max(0, int((time.monotonic() - started) * 1000)),
            )
        except Exception:
            # The call result is never hidden by a post-action audit failure.
            pass


Runner = OperationRunner
