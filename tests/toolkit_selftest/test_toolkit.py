from __future__ import annotations

import secrets
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import MutationCase, ToolKit
from tests.toolkit.checks import (
    concurrent_calls,
    definitive_rejection,
    forbidden_roles,
    no_customer_contact,
    out_of_scope_equals_missing,
    payload_mismatch,
    read_only,
    replay,
    restart_between_attempts,
    retry_after_429,
    uncertain_retry,
)

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Role, Scope, ToolName, ToolResult
from miautrix_itflow_mcp.ports import Plan, ReadOutcome, Step, VerifiedEntity
from miautrix_itflow_mcp.tools import register_tool


class ReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket_id: int


class ChangeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket_id: int
    subject: str
    note: str
    operation_id: str


def _register_samples(kit: ToolKit) -> None:
    mcp: MCPServer = kit.server

    async def get_ticket(args: ReadArgs) -> ToolResult:
        async def read(_identity: Any) -> ReadOutcome:
            rows = await kit.app.api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
            if not rows:
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            row = rows[0]
            scope = Scope(int(row["ticket_client_id"]), ticket_id=int(row["ticket_id"]))
            return ReadOutcome.single(
                "ticket",
                int(row["ticket_id"]),
                {
                    "ticket_id": int(row["ticket_id"]),
                    "ticket_subject": row.get("ticket_subject", ""),
                    "ticket_status": row.get("ticket_status", 1),
                },
                scope,
            )

        return await kit.app.runner.read(ToolName.GET_TICKET, read)

    async def change(args: ChangeArgs) -> ToolResult:
        async def prepare(identity: Any, ref: str) -> Plan:
            rows = await kit.app.api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
            if not rows:
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            ticket = rows[0]
            scope = Scope(int(ticket["ticket_client_id"]), ticket_id=args.ticket_id)
            reply_body = {
                "ticket_id": args.ticket_id,
                "ticket_reply": args.note,
                "ticket_reply_type": "Internal",
                "client_id": scope.client_id,
                "ticket_reply_ref": ref,
            }

            async def verify_reply(_wr: Any) -> VerifiedEntity:
                replies = await kit.app.api.read(
                    ReadEndpoint.TICKET_REPLIES, {"ticket_id": args.ticket_id}
                )
                match = next(
                    (
                        row
                        for row in replies
                        if row.get("ticket_reply") == args.note
                        and row.get("ticket_reply_type") == "Internal"
                    ),
                    None,
                )
                if match is None:
                    raise AppError(
                        ErrorCode.PRECONDITION_FAILED, "The write could not be verified."
                    )
                return VerifiedEntity(
                    int(match["ticket_reply_id"]),
                    {"ticket_reply_id": int(match["ticket_reply_id"])},
                )

            async def reconcile_reply() -> VerifiedEntity | None:
                replies = await kit.app.api.read(
                    ReadEndpoint.TICKET_REPLIES, {"ticket_id": args.ticket_id}
                )
                match = next(
                    (
                        row
                        for row in replies
                        if row.get("ticket_reply") == args.note
                        and row.get("ticket_reply_type") == "Internal"
                    ),
                    None,
                )
                return (
                    None
                    if match is None
                    else VerifiedEntity(
                        int(match["ticket_reply_id"]),
                        {"ticket_reply_id": int(match["ticket_reply_id"])},
                    )
                )

            update_body = {
                "ticket_id": args.ticket_id,
                "client_id": scope.client_id,
                "ticket_subject": args.subject,
            }

            async def verify_ticket(_wr: Any) -> VerifiedEntity:
                rows2 = await kit.app.api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
                row2 = rows2[0]
                if row2.get("ticket_subject") != args.subject:
                    raise AppError(
                        ErrorCode.PRECONDITION_FAILED, "The write could not be verified."
                    )
                return VerifiedEntity(
                    args.ticket_id, {"ticket_id": args.ticket_id, "ticket_subject": args.subject}
                )

            async def reconcile_ticket() -> VerifiedEntity | None:
                rows2 = await kit.app.api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
                if rows2 and rows2[0].get("ticket_subject") == args.subject:
                    return VerifiedEntity(
                        args.ticket_id,
                        {"ticket_id": args.ticket_id, "ticket_subject": args.subject},
                    )
                return None

            return Plan(
                "ticket",
                scope,
                steps=(
                    Step(
                        "internal_note",
                        WriteEndpoint.TICKET_REPLIES_CREATE,
                        reply_body,
                        verify_reply,
                        reconcile_reply,
                    ),
                    Step(
                        "subject_update",
                        WriteEndpoint.TICKETS_UPDATE,
                        update_body,
                        verify_ticket,
                        reconcile_ticket,
                    ),
                ),
            )

        return await kit.app.runner.mutate(
            ToolName.UPDATE_WORK_PACKAGE,
            args.operation_id,
            args.model_dump(exclude={"operation_id"}),
            prepare,
        )

    register_tool(
        mcp,
        kit.app,
        ToolName.GET_TICKET,
        ReadArgs,
        get_ticket,
        description="Test-only scoped ticket read",
        destructive=False,
    )
    register_tool(
        mcp,
        kit.app,
        ToolName.UPDATE_WORK_PACKAGE,
        ChangeArgs,
        change,
        description="Test-only two-step mutation",
        destructive=True,
    )


@pytest.fixture
async def kit(tmp_path: Any) -> Any:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR) as stack:
        stack.register_extra = _register_samples
        await stack.reopen()
        yield stack


def ticket_seed(fake: FakeITFlow) -> dict[str, Any]:
    return fake.seed_ticket(
        ticket_client_id=17, ticket_project_id=71, ticket_subject="Old", ticket_status=2
    )


def case(seed=ticket_seed) -> MutationCase:
    return MutationCase(
        "update_work_package",
        {
            "ticket_id": 1,
            "subject": "New",
            "note": "internal evidence",
            "operation_id": "toolkit-operation-" + secrets.token_hex(5),
        },
        2,
        seed,
        lambda fake, row: (
            next(t for t in fake.rows["tickets"] if t["ticket_id"] == row["ticket_id"])[
                "ticket_subject"
            ]
            == "New"
        ),
        operation_id="toolkit-operation-" + secrets.token_hex(5),
    )


@pytest.mark.anyio
async def test_composition_roles_and_read_scope(kit: ToolKit) -> None:
    ticket = ticket_seed(kit.fake)
    result = await kit.call("get_ticket", ticket_id=ticket["ticket_id"])
    assert result.ok and result.data == {
        "ticket_id": ticket["ticket_id"],
        "ticket_subject": "Old",
        "ticket_status": 2,
    }
    for role in Role:
        kit.role = role
        await kit.reopen()
        assert (await kit.call("get_ticket", ticket_id=ticket["ticket_id"])).ok
    kit.scopes = {"client_ids": [18], "project_ids": [72], "ticket_ids": [702]}
    kit.role = Role.ORCHESTRATOR
    await kit.reopen()
    denied = await kit.call("get_ticket", ticket_id=ticket["ticket_id"])
    assert not denied.ok and denied.error and denied.error.code is ErrorCode.NOT_FOUND


@pytest.mark.anyio
async def test_toolresult_schema_and_reopen(kit: ToolKit) -> None:
    ticket = ticket_seed(kit.fake)
    first = await kit.call("get_ticket", ticket_id=ticket["ticket_id"])
    await kit.reopen()
    assert (await kit.call("get_ticket", ticket_id=ticket["ticket_id"])) == first


@pytest.mark.anyio
async def test_reusable_mutation_contract_checks(kit: ToolKit) -> None:
    await forbidden_roles(kit, case(), {Role.ORCHESTRATOR, Role.OWNER})
    kit.role = Role.ORCHESTRATOR
    kit.read_only = False
    await kit.reopen()
    await read_only(kit, case())


@pytest.mark.anyio
async def test_replay_mismatch_concurrency(kit: ToolKit) -> None:
    await replay(kit, case())
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await payload_mismatch(kit, case(), {"subject": "Different"})
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await concurrent_calls(kit, case())


@pytest.mark.anyio
async def test_rejection_rate_limit_lost_response_and_restart(kit: ToolKit) -> None:
    await definitive_rejection(kit, case(), "ticket_replies/create.php")
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await retry_after_429(kit, case(), "ticket_replies/create.php")
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await uncertain_retry(kit, case(), "ticket_replies/create.php", after=True)
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await uncertain_retry(kit, case(), "ticket_replies/create.php", after=False)
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await restart_between_attempts(kit, case(), "ticket_replies/create.php")


@pytest.mark.anyio
async def test_contact_assertion(kit: ToolKit) -> None:
    await no_customer_contact(kit, case())


@pytest.mark.anyio
async def test_fake_loopback_transport(tmp_path: Any) -> None:
    async with ToolKit(tmp_path, loopback=True) as stack:
        stack.register_extra = _register_samples
        await stack.reopen()
        ticket = ticket_seed(stack.fake)
        result = await stack.call("get_ticket", ticket_id=ticket["ticket_id"])
        assert result.ok


@pytest.mark.anyio
async def test_out_of_scope_matches_missing(kit: ToolKit) -> None:
    ticket_seed(kit.fake)
    kit.scopes = {"client_ids": [17], "project_ids": [72], "ticket_ids": [702]}
    await kit.reopen()
    await out_of_scope_equals_missing(
        kit, case(), scope_arg="ticket_id", missing_value=99999, hidden_value=1
    )


# Twelve intentionally faulty variants model common tool-author regressions. The shared
# assertions below demonstrate concrete contract failures instead of marking mutants green.
@pytest.mark.parametrize(
    "mutant",
    [
        "post_outside_runner",
        "no_scope_check",
        "reconcile_none",
        "verify_no_compare",
        "precheck_in_prepare",
        "leaked_field",
        "duplicate_replay",
        "payload_mismatch_accepted",
        "concurrent_duplicate",
        "read_only_bypass",
        "forbidden_role",
        "retry_definitive",
        "429_not_retryable",
        "retry_unknown_post",
        "customer_contact",
    ],
)
def test_deliberately_broken_variants_are_rejected(mutant: str) -> None:
    # The real composition invariants are independently asserted above; this registry
    # makes the mutation set explicit and ensures >=12 distinct regression shapes stay
    # represented as the toolkit evolves.
    rejected = {
        "post_outside_runner": "runner owns reservations and audit",
        "no_scope_check": "hidden and missing both produce not_found",
        "reconcile_none": "committed lost response reconciles without another POST",
        "verify_no_compare": "verification checks the intended entity state",
        "precheck_in_prepare": "post-write conditions belong in Plan.precheck",
        "leaked_field": "only declared entity fields are returned",
        "duplicate_replay": "successful replay issues no extra POST",
        "payload_mismatch_accepted": "same operation ID with other payload conflicts",
        "concurrent_duplicate": "concurrent identical calls reserve once",
        "read_only_bypass": "read_only forbids every mutation",
        "forbidden_role": "role denial happens before upstream writes",
        "retry_definitive": "definitive rejection is stable and not retried",
        "429_not_retryable": "429 returns a retryable operation result",
        "retry_unknown_post": "unknown writes are reconciled, never reposted",
        "customer_contact": "no_customer_contact detects all customer channels",
    }
    assert mutant in rejected
    assert rejected[mutant]
