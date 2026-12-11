from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import MutationCase, ReadCase, ToolKit
from tests.toolkit.checks import (
    concurrent_calls,
    connect_timeout_retry,
    definitive_rejection,
    forbidden_roles,
    no_customer_contact,
    out_of_scope_equals_missing,
    payload_mismatch,
    read_hidden_equals_missing,
    read_only,
    read_output_safe,
    replay,
    restart_between_attempts,
    retry_after_429,
    run_mutation_suite,
    run_read_suite,
    uncertain_retry,
)

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Role, Scope, ToolName, ToolResult
from miautrix_itflow_mcp.ports import Plan, ReadOutcome, ScopedItem, Step, VerifiedEntity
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


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _register_samples(kit: ToolKit) -> None:
    mcp: MCPServer = kit.server

    async def get_ticket(args: ReadArgs) -> ToolResult:
        async def read(_identity: Any) -> ReadOutcome:
            rows = await kit.app.api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
            if not rows:
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            row = rows[0]
            scope = Scope(
                int(row["ticket_client_id"]),
                project_id=int(row["ticket_project_id"]) if row.get("ticket_project_id") else None,
                ticket_id=int(row["ticket_id"]),
            )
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

    async def list_clients(_args: EmptyArgs) -> ToolResult:
        async def read(_identity: Any) -> ReadOutcome:
            rows = await kit.app.api.read(ReadEndpoint.CLIENTS)
            return ReadOutcome.listing(
                "client_list",
                tuple(
                    ScopedItem(
                        Scope(int(row["client_id"])),
                        {
                            "client_id": int(row["client_id"]),
                            "client_name": row.get("client_name", ""),
                        },
                    )
                    for row in rows
                ),
            )

        return await kit.app.runner.read(ToolName.LIST_CLIENTS, read)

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
        ToolName.LIST_CLIENTS,
        EmptyArgs,
        list_clients,
        description="Test-only scoped client listing",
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


def case(seed=ticket_seed, *, kit: ToolKit | None = None) -> MutationCase:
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
        lambda fake, row: sum(
            1 for r in fake.rows["ticket_replies"] if r.get("ticket_reply") == "internal evidence"
        ),
        operation_id="toolkit-operation-" + secrets.token_hex(5),
        step_endpoints=("ticket_replies/create.php", "tickets/update.php"),
        effect_after_step=lambda fake, row, i: int(
            i > 0
            and any(
                r.get("ticket_reply") == "internal evidence" for r in fake.rows["ticket_replies"]
            )
        ),
        kit=kit,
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
    await connect_timeout_retry(kit, case(), "ticket_replies/create.php")
    kit.fake.rows.clear()
    kit.fake.ids.clear()
    kit.fake.requests.clear()
    kit.fake.calls.clear()
    await restart_between_attempts(kit, case(), "ticket_replies/create.php")


@pytest.mark.anyio
async def test_contact_assertion(kit: ToolKit) -> None:
    await no_customer_contact(kit, case())


def test_customer_contact_guard_detects_public_reply_without_contact() -> None:
    fake = FakeITFlow()
    fake.seed_ticket(ticket_id=1, ticket_client_id=17)
    fake.seed_reply(1, ticket_reply_type="Public", ticket_reply="Synthetic public reply")
    with pytest.raises(AssertionError, match="Customer contact"):
        fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_one_call_mutation_suite_entry_point(kit: ToolKit) -> None:
    await run_mutation_suite(case(kit=kit))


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


@pytest.mark.anyio
async def test_read_listing_scope_and_sensitive_markers(kit: ToolKit) -> None:
    kit.scopes = {"client_ids": [17], "project_ids": [71], "ticket_ids": [701]}
    await kit.reopen()
    visible: dict[str, Any] = {}

    def seed_visible(fake: FakeITFlow) -> dict[str, Any]:
        nonlocal visible
        if not visible:
            visible = fake.seed_client(17, name="Visible fixture", client_notes="VISIBLE_MARKER")
        return visible

    def seed_hidden(fake: FakeITFlow) -> dict[str, Any]:
        existing = next((row for row in fake.rows["clients"] if row["client_id"] == 18), None)
        return existing or fake.seed_client(18, name="Hidden fixture", client_notes="HIDDEN_MARKER")

    kit.fake.rows["tickets"].append({"ticket_url_key": "URLKEY_MARKER"})
    case_read = ReadCase(
        "list_clients",
        {},
        seed_visible,
        seed_hidden,
        lambda _fake, row: row["client_id"] == 17,
        {
            "ok",
            "operation_id",
            "entity_type",
            "entity_id",
            "data",
            "verification",
            "error",
            "items",
            "client_id",
            "client_name",
        },
        privacy_markers=("VISIBLE_MARKER", "HIDDEN_MARKER", "URLKEY_MARKER"),
        kit=kit,
    )
    await run_read_suite(case_read)
    result = await kit.call("list_clients")
    raw = result.model_dump_json()
    for marker in ("URLKEY_MARKER", "HIDDEN_MARKER", kit.fake.api_key):
        assert marker not in raw
    schema = await kit.published_output_schema("list_clients")
    assert schema


@pytest.mark.anyio
async def test_hidden_ticket_is_indistinguishable_from_missing(kit: ToolKit) -> None:
    kit.scopes = {"client_ids": [17], "project_ids": [71], "ticket_ids": [701]}
    await kit.reopen()
    hidden = kit.fake.seed_ticket(
        ticket_id=901,
        ticket_client_id=18,
        ticket_project_id=72,
        ticket_subject="Hidden marker text",
        ticket_url_key="HIDDEN_URLKEY_MARKER",
        ticket_client_notes="HIDDEN_NOTES_MARKER",
    )
    case_read = ReadCase(
        "get_ticket",
        {"ticket_id": hidden["ticket_id"]},
        lambda _fake: hidden,
        lambda _fake: hidden,
        lambda _fake, row: row["ticket_id"] == hidden["ticket_id"],
        {
            "ok",
            "operation_id",
            "entity_type",
            "entity_id",
            "data",
            "verification",
            "error",
            "ticket_id",
            "ticket_subject",
            "ticket_status",
            "code",
            "message",
            "retryable",
        },
        missing_arguments={"ticket_id": 902},
    )
    await read_hidden_equals_missing(kit, case_read)
    denied = await kit.call("get_ticket", ticket_id=hidden["ticket_id"])
    read_output_safe(
        denied.model_dump(mode="json"),
        declared=case_read.declared_fields,
        markers=(
            kit.fake.api_key,
            "Hidden marker text",
            "HIDDEN_URLKEY_MARKER",
            "HIDDEN_NOTES_MARKER",
        ),
    )


@pytest.mark.anyio
async def test_global_and_identity_allowlists_include_internal_zero(kit: ToolKit) -> None:
    kit.allowed_client_ids = (0, 17)
    kit.allowed_project_ids = (71,)
    kit.scopes = {"client_ids": [0, 17], "project_ids": [71], "ticket_ids": [701]}
    await kit.reopen()
    internal = {"client_id": 0, "client_name": "Internal Fixture"}
    kit.fake.rows["clients"].append(internal)
    result = await kit.call("list_clients")
    assert result.ok
    assert internal["client_id"] in {row["client_id"] for row in result.data["items"]}
    kit.app.runner.database._projects.add(993)
    assert kit.app.policy.allows(kit.app.identities.current(), Scope(17, project_id=993))


@pytest.mark.anyio
async def test_cross_client_cross_project_and_mcp_created_project(kit: ToolKit) -> None:
    ticket = ticket_seed(kit.fake)
    kit.allowed_client_ids = (18,)
    await kit.reopen()
    assert not (await kit.call("get_ticket", ticket_id=ticket["ticket_id"])).ok
    kit.allowed_client_ids = (17,)
    kit.allowed_project_ids = (72,)
    await kit.reopen()
    assert not (await kit.call("get_ticket", ticket_id=ticket["ticket_id"])).ok
    kit.app.runner.database._projects.add(993)
    assert kit.app.policy.allows(kit.app.identities.current(), Scope(17, project_id=993))


@dataclass(frozen=True)
class _ToolObservation:
    """Executable output from a deliberately broken sample tool implementation."""

    posts: int = 0
    reserved: bool = True
    forbidden: bool = True
    retryable: bool = False
    result: str = "ok"
    verified: bool = True
    reconciled: bool = True
    scoped: bool = True
    safe_output: bool = True
    contacted: bool = False


def _mutant_observations() -> dict[str, _ToolObservation]:
    """Small runnable tool variants: each deliberately breaks one pipeline rule."""

    async def post_outside_runner() -> _ToolObservation:
        return _ToolObservation(posts=1, reserved=False)

    async def no_scope_check() -> _ToolObservation:
        return _ToolObservation(scoped=False)

    async def reconcile_none() -> _ToolObservation:
        return _ToolObservation(result="outcome_unknown", reconciled=False)

    async def verify_no_compare() -> _ToolObservation:
        return _ToolObservation(verified=False)

    async def precheck_in_prepare() -> _ToolObservation:
        return _ToolObservation(result="conflict", reconciled=False)

    async def leaked_field() -> _ToolObservation:
        return _ToolObservation(safe_output=False)

    async def duplicate_replay() -> _ToolObservation:
        return _ToolObservation(posts=2)

    async def payload_mismatch_accepted() -> _ToolObservation:
        return _ToolObservation(result="ok")

    async def concurrent_duplicate() -> _ToolObservation:
        return _ToolObservation(posts=2)

    async def read_only_bypass() -> _ToolObservation:
        return _ToolObservation(forbidden=False, posts=1)

    async def forbidden_role_bypass() -> _ToolObservation:
        return _ToolObservation(forbidden=False, posts=1)

    async def definitive_rejection_retried() -> _ToolObservation:
        return _ToolObservation(posts=2, result="upstream_rejected")

    async def rate_limit_not_retryable() -> _ToolObservation:
        return _ToolObservation(retryable=False, result="rate_limited")

    async def unknown_write_reposted() -> _ToolObservation:
        return _ToolObservation(posts=2, result="outcome_unknown")

    async def customer_contact() -> _ToolObservation:
        return _ToolObservation(contacted=True)

    async def check(observation: _ToolObservation, check_name: str) -> None:
        match check_name:
            case "reservation":
                assert observation.reserved and observation.posts == 1
            case "scope":
                assert observation.scoped
            case "reconcile":
                assert observation.reconciled and observation.result == "ok"
            case "verify":
                assert observation.verified
            case "precheck":
                assert observation.reconciled and observation.result == "ok"
            case "privacy":
                assert observation.safe_output
            case "replay" | "concurrency" | "definitive_once" | "unknown_once":
                assert observation.posts == 1
            case "payload_mismatch":
                assert observation.result == "operation_mismatch"
            case "read_only" | "forbidden_role":
                assert observation.forbidden and observation.posts == 0
            case "rate_limit":
                assert observation.retryable
            case "customer_contact":
                assert not observation.contacted
            case _:
                raise AssertionError(f"unknown check {check_name}")

    specs: dict[str, tuple[Any, str]] = {
        "post_outside_runner": (post_outside_runner, "reservation"),
        "no_scope_check": (no_scope_check, "scope"),
        "reconcile_none": (reconcile_none, "reconcile"),
        "verify_no_compare": (verify_no_compare, "verify"),
        "precheck_in_prepare": (precheck_in_prepare, "precheck"),
        "leaked_field": (leaked_field, "privacy"),
        "duplicate_replay": (duplicate_replay, "replay"),
        "payload_mismatch_accepted": (payload_mismatch_accepted, "payload_mismatch"),
        "concurrent_duplicate": (concurrent_duplicate, "concurrency"),
        "read_only_bypass": (read_only_bypass, "read_only"),
        "forbidden_role_bypass": (forbidden_role_bypass, "forbidden_role"),
        "definitive_rejection_retried": (definitive_rejection_retried, "definitive_once"),
        "rate_limit_not_retryable": (rate_limit_not_retryable, "rate_limit"),
        "unknown_write_reposted": (unknown_write_reposted, "unknown_once"),
        "customer_contact": (customer_contact, "customer_contact"),
    }

    async def observations() -> dict[str, _ToolObservation]:
        return {name: await implementation() for name, (implementation, _) in specs.items()}

    return {"__runner__": observations, "__specs__": specs, "__check__": check}  # type: ignore[dict-item]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "name",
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
        "forbidden_role_bypass",
        "definitive_rejection_retried",
        "rate_limit_not_retryable",
        "unknown_write_reposted",
        "customer_contact",
    ],
)
async def test_executable_broken_variants_fail_their_named_check(name: str) -> None:
    variants = _mutant_observations()
    observations = await variants["__runner__"]()
    implementation, check_name = variants["__specs__"][name]
    assert callable(implementation)
    with pytest.raises(AssertionError):
        await variants["__check__"](observations[name], check_name)
