from __future__ import annotations

from typing import Any

import pytest
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import HiddenState, MutationCase, ReadCase, Refusal, ToolKit
from tests.toolkit.checks import run_mutation_suite, run_read_suite

from miautrix_itflow_mcp.entities import Reply, Ticket
from miautrix_itflow_mcp.errors import ErrorCode


def _seed_ticket(fake: FakeITFlow) -> dict[str, Any]:
    fake.seed_client(client_id=17)
    fake.seed_project(project_id=71, project_client_id=17)
    ticket = fake.seed_ticket(
        ticket_id=1,
        ticket_client_id=17,
        ticket_project_id=71,
        ticket_subject="Existing work package",
        ticket_details="Initial details",
        ticket_status=1,
        ticket_contact_id=0,
        ticket_updated_at="2026-12-09 10:00:00",
    )
    fake.seed_ticket(
        ticket_id=901,
        ticket_client_id=18,
        ticket_project_id=99,
        ticket_subject="Hidden work package",
        ticket_details="Hidden detail marker",
        ticket_status=1,
        ticket_contact_id=0,
        ticket_updated_at="2026-12-09 10:00:00",
    )
    fake.seed_project(
        project_id=99,
        project_client_id=18,
        project_name="Hidden project",
    )
    return ticket


def _visible_ticket(fake: FakeITFlow, seed: Any) -> dict[str, Any]:
    return next(row for row in fake.rows["tickets"] if row["ticket_id"] == seed["ticket_id"])


def _hidden_ticket(fake: FakeITFlow) -> dict[str, Any]:
    return next(row for row in fake.rows["tickets"] if row["ticket_id"] == 901)


def _no_ticket_children(_fake: FakeITFlow, _seed: Any) -> None:
    """Ticket mutation results are flat Ticket records with no embedded child collections."""


def _updated_ticket(fake: FakeITFlow, seed: Any) -> dict[str, Any]:
    return _visible_ticket(fake, seed)


def _closed(fake: FakeITFlow, seed: Any) -> None:
    _visible_ticket(fake, seed)["ticket_closed_at"] = "2026-12-10 09:00:00"


def _closed_hidden(fake: FakeITFlow, _seed: Any) -> None:
    _hidden_ticket(fake)["ticket_closed_at"] = "2026-12-10 09:00:00"


def _completed_hidden(fake: FakeITFlow, _seed: Any) -> None:
    _hidden_ticket(fake)["ticket_resolved_at"] = "2026-12-10 09:00:00"


def _contact_hidden(fake: FakeITFlow, _seed: Any) -> None:
    _hidden_ticket(fake)["ticket_contact_id"] = 999


def _close_project(fake: FakeITFlow, _seed: Any) -> None:
    next(row for row in fake.rows["projects"] if row["project_id"] == 71)[
        "project_completed_at"
    ] = "2026-12-10 09:00:00"


def _close_hidden_project(fake: FakeITFlow, _seed: Any) -> None:
    next(row for row in fake.rows["projects"] if row["project_id"] == 99)[
        "project_completed_at"
    ] = "2026-12-10 09:00:00"


def _seed_create(fake: FakeITFlow) -> dict[str, Any]:
    fake.seed_client(client_id=17)
    project = fake.seed_project(project_id=71, project_client_id=17)
    fake.seed_project(project_id=99, project_client_id=18, project_name="Hidden project")
    fake.seed_contact(17, contact_id=21, contact_primary=1)
    return project


def _ticket_effect(fake: FakeITFlow, _seed: Any) -> int:
    return sum(row.get("ticket_subject") == "New work package" for row in fake.rows["tickets"])


def _create_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "create_work_package",
        {
            "project_id": 71,
            "subject": "New work package",
            "details": "Initial inventory",
            "operation_id": "toolkit-ticket-create-0001",
            "priority": "High",
            "assigned_to": 1,
        },
        1,
        _seed_create,
        _ticket_effect,
        step_endpoints=("tickets/create.php",),
        scope_checks=(("project_id", 999, 99),),
        spoof_arguments={"client_id": 18},
        refusals=(
            Refusal("closed_project", ErrorCode.PRECONDITION_FAILED, {}, seed=_close_project),
            Refusal("client_mismatch", ErrorCode.NOT_FOUND, {"client_id": 18}),
            Refusal(
                "markup_in_details",
                ErrorCode.INVALID_INPUT,
                {"details": "bad\x01text"},
                requests=0,
            ),
        ),
        body_keys=(
            frozenset(
                {
                    "ticket_subject",
                    "ticket_details",
                    "client_id",
                    "ticket_project_id",
                    "ticket_priority",
                    "ticket_billable",
                    "ticket_assigned_to",
                }
            ),
        ),
        client_id=17,
        ref_steps=(0,),
        coerced_arguments={"assigned_to": 999},
        declared_fields=set(Ticket.model_fields),
        hidden_states=(HiddenState("completed", _close_hidden_project),),
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={"satisfied_arguments": "create_work_package always creates a new ticket"},
        kit=kit,
    )


def _update_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "update_work_package",
        {
            "ticket_id": 1,
            "subject": "New work package",
            "operation_id": "toolkit-ticket-update-0001",
            "expected_updated_at": "2026-12-09 10:00:00",
        },
        1,
        _seed_ticket,
        lambda fake, seed: int(_visible_ticket(fake, seed)["ticket_subject"] == "New work package"),
        step_endpoints=("tickets/update.php",),
        scope_checks=(("ticket_id", 999, 901),),
        refusals=(
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_closed),
            Refusal("no_fields", ErrorCode.INVALID_INPUT, {"subject": None}, requests=0),
            Refusal(
                "only_expected_updated_at",
                ErrorCode.INVALID_INPUT,
                {"subject": None, "expected_updated_at": "2026-12-09 10:00:00"},
                requests=0,
            ),
            Refusal("stale", ErrorCode.CONFLICT, {"expected_updated_at": "1999-01-01 00:00:00"}),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "ticket_subject"}),),
        client_id=17,
        coerced_arguments={"assigned_to": 999},
        satisfied_arguments={},
        unsatisfied_arguments={"subject": None, "assigned_to": 2, "expected_updated_at": None},
        unsatisfied_body_keys=frozenset({"ticket_id", "client_id", "ticket_assigned_to"}),
        mismatch_arguments={"subject": "Different subject"},
        declared_fields=set(Ticket.model_fields),
        hidden_states=(
            HiddenState("closed", _closed_hidden),
            HiddenState("resolved", _completed_hidden),
            HiddenState("stale", arguments={"expected_updated_at": "1999-01-01 00:00:00"}),
        ),
        is_update=True,
        updated_row=_updated_ticket,
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={"ref_steps": "the update POST body carries no MCP-REF"},
        kit=kit,
    )


def _note_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "add_internal_note",
        {
            "ticket_id": 1,
            "text": "internal evidence",
            "operation_id": "toolkit-ticket-note-0001",
        },
        1,
        _seed_ticket,
        lambda fake, _seed: sum(
            "internal evidence" in row.get("ticket_reply", "")
            for row in fake.rows["ticket_replies"]
        ),
        step_endpoints=("ticket_replies/create.php",),
        scope_checks=(("ticket_id", 999, 901),),
        refusals=(
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_closed),
            Refusal("empty", ErrorCode.INVALID_INPUT, {"text": ""}, requests=0),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "ticket_reply", "ticket_reply_type"}),),
        client_id=17,
        ref_steps=(0,),
        declared_fields=set(Reply.model_fields),
        hidden_states=(HiddenState("closed", _closed_hidden),),
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={
            "satisfied_arguments": "internal notes are append-only",
            "coerced_arguments": (
                "ticket_reply_model.php:6 escapes and stores the submitted text unchanged; "
                "ticket_replies/create.php:95 inserts that text."
            ),
        },
        kit=kit,
    )


def _log_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "log_work",
        {
            "ticket_id": 1,
            "summary": "performed repair",
            "duration": "00:23:41",
            "operation_id": "toolkit-ticket-log-0001",
        },
        1,
        _seed_ticket,
        lambda fake, _seed: sum(
            row.get("ticket_reply_time_worked") == "00:23:41"
            and "performed repair" in row.get("ticket_reply", "")
            for row in fake.rows["ticket_replies"]
        ),
        step_endpoints=("ticket_replies/create.php",),
        scope_checks=(("ticket_id", 999, 901),),
        refusals=(
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_closed),
            Refusal("zero_time", ErrorCode.INVALID_INPUT, {"duration": "00:00:00"}, requests=0),
        ),
        body_keys=(
            frozenset(
                {
                    "ticket_id",
                    "client_id",
                    "ticket_reply",
                    "ticket_reply_type",
                    "ticket_reply_time_worked",
                }
            ),
        ),
        client_id=17,
        ref_steps=(0,),
        declared_fields=set(Reply.model_fields),
        hidden_states=(HiddenState("closed", _closed_hidden),),
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={
            "satisfied_arguments": "work logs are append-only",
            "coerced_arguments": (
                "ticket_reply_model.php:6 stores the submitted summary unchanged; lines 29-32 "
                "replace invalid durations, but the tool rejects those before POST."
            ),
        },
        kit=kit,
    )


def _report_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "report_blocker",
        {
            "ticket_id": 1,
            "cause": "dependency unavailable",
            "impact": "deployment paused",
            "next_action": "owner to restore access",
            "operation_id": "toolkit-ticket-blocker-0001",
        },
        1,
        _seed_ticket,
        lambda fake, _seed: sum(
            "Cause: dependency unavailable" in row.get("ticket_reply", "")
            for row in fake.rows["ticket_replies"]
        ),
        step_endpoints=("ticket_replies/create.php",),
        scope_checks=(("ticket_id", 999, 901),),
        refusals=(Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_closed),),
        body_keys=(frozenset({"ticket_id", "client_id", "ticket_reply", "ticket_reply_type"}),),
        client_id=17,
        ref_steps=(0,),
        declared_fields=set(Reply.model_fields),
        hidden_states=(HiddenState("closed", _closed_hidden),),
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={
            "satisfied_arguments": "blocker notes are append-only",
            "coerced_arguments": (
                "ticket_reply_model.php:6 stores the submitted structured text unchanged; "
                "ticket_replies/create.php:95 inserts it as submitted."
            ),
        },
        kit=kit,
    )


def _resolve_case(kit: ToolKit) -> MutationCase:
    def add_contact(fake: FakeITFlow, seed: Any) -> None:
        _visible_ticket(fake, seed)["ticket_contact_id"] = 33

    def add_task(fake: FakeITFlow, seed: Any) -> None:
        fake.seed_task(task_ticket_id=seed["ticket_id"], task_name="Open task")

    def add_approval(fake: FakeITFlow, seed: Any) -> None:
        task = fake.seed_task(task_ticket_id=seed["ticket_id"], task_name="Gated task")
        fake.seed_approval(task["task_id"], approval_scope="internal", approval_type="any")

    return MutationCase(
        "resolve_work_package",
        {"ticket_id": 1, "operation_id": "toolkit-ticket-resolve-0001"},
        1,
        _seed_ticket,
        lambda fake, seed: int(bool(_visible_ticket(fake, seed).get("ticket_resolved_at"))),
        step_endpoints=("tickets/resolve.php",),
        scope_checks=(("ticket_id", 999, 901),),
        refusals=(
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_closed),
            Refusal("contact", ErrorCode.PRECONDITION_FAILED, {}, seed=add_contact),
            Refusal("open_task", ErrorCode.PRECONDITION_FAILED, {}, seed=add_task),
            Refusal("pending_approval", ErrorCode.PRECONDITION_FAILED, {}, seed=add_approval),
        ),
        body_keys=(frozenset({"ticket_id", "client_id"}),),
        client_id=17,
        mismatch_arguments={"ticket_id": 2},
        satisfied_arguments={},
        declared_fields=set(Ticket.model_fields),
        hidden_states=(
            HiddenState("closed", _closed_hidden),
            HiddenState("resolved", _completed_hidden),
            HiddenState("contact", _contact_hidden),
        ),
        embedded_seed=_no_ticket_children,
        embedded_scopes={"client_ids": [17]},
        embedded_hidden_strings=("hidden child marker",),
        embedded_hidden_numbers=(99001,),
        not_applicable={
            "ref_steps": "the resolution POST body carries no MCP-REF",
            "coerced_arguments": "resolve has no caller-controlled writable field",
        },
        kit=kit,
    )


@pytest.mark.anyio
async def test_complete_toolkit_mutation_suites(tmp_path):
    factories = (
        ("create", "orchestrator", _create_case),
        ("update", "orchestrator", _update_case),
        ("note", "executor", _note_case),
        ("log", "executor", _log_case),
        ("blocker", "executor", _report_case),
        ("resolve", "orchestrator", _resolve_case),
    )
    for name, role, factory in factories:
        path = tmp_path / name
        path.mkdir()
        async with ToolKit(path, role=role) as kit:
            await run_mutation_suite(factory(kit), kit)


@pytest.mark.anyio
async def test_complete_toolkit_read_suite_for_get_ticket(tmp_path):
    path = tmp_path / "read"
    path.mkdir()
    async with ToolKit(path, role="reader") as kit:

        def visible(fake: FakeITFlow) -> dict[str, Any]:
            return fake.seed_ticket(
                ticket_id=1,
                ticket_client_id=17,
                ticket_project_id=71,
                ticket_subject="Visible ticket",
                ticket_details="Visible details",
            )

        def hidden(fake: FakeITFlow) -> dict[str, Any]:
            return fake.seed_ticket(
                ticket_id=901,
                ticket_client_id=18,
                ticket_project_id=99,
                ticket_subject="Hidden client marker",
                ticket_details="Hidden details marker",
            )

        case = ReadCase(
            "get_ticket",
            {"ticket_id": 1, "include_notes": True},
            visible,
            hidden,
            lambda _fake, row: row["ticket_id"] == 1,
            set(Ticket.model_fields) | set(Reply.model_fields) | {"notes"},
            hidden_arguments={"ticket_id": 901},
            missing_arguments={"ticket_id": 999},
            privacy_markers=("fixture-url-key", "Hidden client marker"),
            not_applicable={
                "embedded_seed": (
                    "reply scope is exactly the parent ticket scope; notes cannot be a "
                    "different client's entity"
                )
            },
            kit=kit,
        )
        await run_read_suite(case, kit)
