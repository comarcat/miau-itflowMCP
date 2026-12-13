from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.toolkit import HiddenState, MutationCase, ReadCase, Refusal, ToolKit
from tests.toolkit.checks import run_mutation_suite, run_read_suite

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Role, Verification


def _task_seed(fake: Any) -> dict[str, Any]:
    ticket = fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
    task = fake.seed_task(
        task_ticket_id=ticket["ticket_id"], ticket_client_id=17, task_name="Initial"
    )
    foreign_task = fake.seed_task(
        task_id=2,
        task_ticket_id=ticket["ticket_id"],
        ticket_client_id=17,
        task_name="Other task",
    )
    hidden_ticket = fake.seed_ticket(
        ticket_id=901, ticket_client_id=18, ticket_project_id=None, ticket_subject="Hidden"
    )
    hidden_task = fake.seed_task(
        task_id=901,
        task_ticket_id=hidden_ticket["ticket_id"],
        ticket_client_id=18,
        task_name="Hidden task",
    )
    return {
        "ticket": ticket,
        "task": task,
        "foreign_task": foreign_task,
        "hidden_ticket": hidden_ticket,
        "hidden_task": hidden_task,
    }


def _create_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "create_task",
        {
            "ticket_id": 1,
            "name": "New task",
            "estimate_minutes": 45,
            "operation_id": "create-task-suite-0001",
        },
        1,
        _task_seed,
        lambda fake, seed: sum(
            row.get("task_ticket_id") == seed["ticket"]["ticket_id"]
            and row.get("task_name") == "New task"
            for row in fake.rows["tasks"]
        ),
        step_endpoints=("tasks/create.php",),
        scope_checks=(
            (
                "ticket_id",
                999999,
                901,
                {"scopes": {"client_ids": [17], "project_ids": [1], "ticket_ids": [1]}},
            ),
        ),
        refusals=(
            Refusal(
                "existing_name",
                ErrorCode.CONFLICT,
                {"name": "New task"},
                lambda fake, seed: fake.seed_task(
                    task_ticket_id=seed["ticket"]["ticket_id"],
                    ticket_client_id=17,
                    task_name="New task",
                ),
            ),
            Refusal("unsafe_name", ErrorCode.INVALID_INPUT, {"name": "<unsafe>"}, requests=0),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "task_name", "task_completion_estimate"}),),
        client_id=17,
        ref_steps=(),
        not_applicable={
            "ref_steps": "Tasks have no MCP-REF field and reconcile by exact task name.",
            "satisfied_arguments": (
                "An exact existing name conflicts by contract rather than satisfying a create."
            ),
            "coerced_arguments": (
                "Inputs are normalized and bounded before sending; valid task values are "
                "not silently coerced."
            ),
            "hidden_states": ("Closed-ticket refusal and scope check cover this creation state."),
            "embedded_seed": (
                "Create task returns one task record, with no embedded project or ticket items."
            ),
        },
        kit=kit,
    )


def _update_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "update_task",
        {"task_id": 1, "name": "Renamed", "operation_id": "update-task-suite-0001"},
        1,
        _task_seed,
        lambda _fake, seed: int(seed["task"].get("task_name") == "Renamed"),
        step_endpoints=("tasks/update.php",),
        scope_checks=(
            (
                "task_id",
                999999,
                901,
                {"scopes": {"client_ids": [17], "project_ids": [1], "ticket_ids": [1]}},
            ),
        ),
        refusals=(
            Refusal("no_fields", ErrorCode.INVALID_INPUT, {"name": None}, requests=0),
            Refusal(
                "only_expected_updated_at",
                ErrorCode.INVALID_INPUT,
                {"name": None, "expected_updated_at": "2026-12-10 12:00:00"},
                requests=0,
            ),
            Refusal(
                "completed",
                ErrorCode.PRECONDITION_FAILED,
                {},
                lambda _fake, seed: seed["task"].update(task_completed_at="2026-12-01 12:00:00"),
            ),
            Refusal(
                "resolved_ticket",
                ErrorCode.PRECONDITION_FAILED,
                {},
                lambda _fake, seed: seed["ticket"].update(ticket_resolved_at="2026-12-01 12:00:00"),
            ),
            Refusal(
                "stale_timestamp",
                ErrorCode.CONFLICT,
                {"expected_updated_at": "2000-01-01 00:00:00"},
            ),
        ),
        body_keys=(frozenset({"task_id", "client_id", "task_name"}),),
        client_id=17,
        satisfied_arguments={"name": "Renamed"},
        unsatisfied_arguments={"order": 4},
        unsatisfied_body_keys=frozenset({"task_id", "client_id", "task_order"}),
        is_update=True,
        updated_row=lambda _fake, seed: seed["task"],
        hidden_states=(
            HiddenState(
                "completed",
                lambda fake, seed: fake.rows["tasks"][-1].update(
                    task_completed_at="2026-12-01 12:00:00"
                ),
            ),
            HiddenState(
                "stale timestamp", arguments={"expected_updated_at": "2000-01-01 00:00:00"}
            ),
        ),
        not_applicable={
            "ref_steps": "Task updates reconcile by comparing current fields, not an MCP-REF.",
            "coerced_arguments": (
                "Valid names and non-negative bounded integers are sent without coercion."
            ),
            "embedded_seed": (
                "Update task returns one task record, with no embedded project or ticket items."
            ),
        },
        kit=kit,
    )


def _complete_case(kit: ToolKit) -> MutationCase:
    def effect_after_step(_fake: Any, seed: Any, applied: int) -> int:
        return int(applied >= 2 and bool(seed["task"].get("task_completed_at")))

    return MutationCase(
        "complete_task",
        {"task_id": 1, "evidence": "Verified fixture", "operation_id": "complete-task-suite-0001"},
        2,
        _task_seed,
        lambda _fake, seed: int(bool(seed["task"].get("task_completed_at"))),
        step_endpoints=("ticket_replies/create.php", "tasks/complete.php"),
        effect_after_step=effect_after_step,
        scope_checks=(
            (
                "task_id",
                999999,
                901,
                {"scopes": {"client_ids": [17], "project_ids": [1], "ticket_ids": [1]}},
            ),
        ),
        refusals=(
            Refusal(
                "pending_approval",
                ErrorCode.PRECONDITION_FAILED,
                {},
                lambda fake, seed: fake.seed_approval(
                    seed["task"]["task_id"],
                    approval_scope="internal",
                    approval_type="specific",
                    approval_required_user_id=2,
                ),
            ),
            Refusal("blank_evidence", ErrorCode.INVALID_INPUT, {"evidence": " "}, requests=0),
        ),
        body_keys=(
            frozenset({"ticket_id", "client_id", "ticket_reply_type", "ticket_reply"}),
            frozenset({"task_id", "client_id"}),
        ),
        client_id=17,
        ref_steps=(0,),
        satisfied_arguments={"evidence": "Verified fixture"},
        foreign_arguments={"task_id": 2},
        hidden_states=(
            HiddenState(
                "pending approval",
                lambda fake, seed: fake.seed_approval(
                    seed["hidden_task"]["task_id"],
                    approval_scope="internal",
                    approval_type="specific",
                    approval_required_user_id=2,
                ),
            ),
        ),
        not_applicable={
            "coerced_arguments": (
                "Evidence is bounded and escaped; valid evidence is not silently coerced."
            ),
            "embedded_seed": (
                "Complete task returns one task record, with no embedded project or ticket items."
            ),
        },
        kit=kit,
    )


def _approval_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "request_approval",
        {"task_id": 1, "operation_id": "request-approval-suite-0001"},
        1,
        _task_seed,
        lambda fake, seed: sum(
            row.get("approval_task_id") == seed["task"]["task_id"]
            and row.get("approval_required_user_id") == 2
            and row.get("approval_status") == "pending"
            for row in fake.rows["task_approvals"]
        ),
        step_endpoints=("task_approvals/create.php",),
        scope_checks=(
            (
                "task_id",
                999999,
                901,
                {"scopes": {"client_ids": [17], "project_ids": [1], "ticket_ids": [1]}},
            ),
        ),
        refusals=(
            Refusal(
                "completed",
                ErrorCode.PRECONDITION_FAILED,
                {},
                lambda _fake, seed: seed["task"].update(task_completed_at="2026-12-01 12:00:00"),
            ),
            Refusal(
                "closed_ticket",
                ErrorCode.PRECONDITION_FAILED,
                {},
                lambda _fake, seed: seed["ticket"].update(ticket_closed_at="2026-12-01 12:00:00"),
            ),
        ),
        body_keys=(
            frozenset(
                {
                    "task_id",
                    "client_id",
                    "approval_scope",
                    "approval_type",
                    "approval_required_user_id",
                }
            ),
        ),
        client_id=17,
        satisfied_arguments={},
        mismatch_arguments={"task_id": 999999},
        hidden_states=(
            HiddenState(
                "completed",
                lambda _fake, seed: seed["hidden_task"].update(
                    task_completed_at="2026-12-01 12:00:00"
                ),
            ),
        ),
        not_applicable={
            "ref_steps": (
                "Approvals reconcile by pending state, approver and type; no MCP-REF exists."
            ),
            "coerced_arguments": (
                "Approver is fixed by configuration and validated as active before POST."
            ),
            "embedded_seed": (
                "Approval request returns one approval record for the same task, not a container."
            ),
        },
        kit=kit,
    )


def _read_task_case() -> ReadCase:
    def seed_visible(fake: Any) -> dict[str, Any]:
        ticket = fake.seed_ticket(ticket_id=1, ticket_client_id=17, ticket_project_id=None)
        return fake.seed_task(task_id=1, task_ticket_id=ticket["ticket_id"], ticket_client_id=17)

    def seed_hidden(fake: Any) -> dict[str, Any]:
        ticket = fake.seed_ticket(ticket_id=901, ticket_client_id=18, ticket_project_id=None)
        return fake.seed_task(
            task_id=901,
            task_ticket_id=ticket["ticket_id"],
            ticket_client_id=18,
            task_name="HIDDEN_TASK_NAME",
        )

    fields = {
        "task_id",
        "task_name",
        "task_status",
        "task_order",
        "task_completion_estimate",
        "task_completed_at",
        "task_completed_by",
        "task_created_at",
        "task_updated_at",
        "task_ticket_id",
        "ticket_reference",
        "ticket_client_id",
        "approvals",
        "approval_id",
        "approval_scope",
        "approval_type",
        "approval_required_user_id",
        "approval_status",
        "approval_created_by",
        "approval_approved_by",
        "approval_task_id",
    }
    return ReadCase(
        "list_tasks",
        {"ticket_id": 1},
        seed_visible,
        seed_hidden,
        lambda _fake, task: task["task_id"] == 1,
        fields,
        hidden_arguments={"ticket_id": 901},
        missing_arguments={"ticket_id": 999999},
        not_applicable={
            "embedded_seed": "Tasks are listed by a ticket and have no embedded container data."
        },
    )


def _read_approval_case() -> ReadCase:
    def seed_visible(fake: Any) -> dict[str, Any]:
        ticket = fake.seed_ticket(ticket_id=1, ticket_client_id=17, ticket_project_id=None)
        return fake.seed_task(task_id=1, task_ticket_id=ticket["ticket_id"], ticket_client_id=17)

    def seed_hidden(fake: Any) -> dict[str, Any]:
        ticket = fake.seed_ticket(ticket_id=901, ticket_client_id=18, ticket_project_id=None)
        return fake.seed_task(
            task_id=901,
            task_ticket_id=ticket["ticket_id"],
            ticket_client_id=18,
            task_name="HIDDEN_APPROVAL_TASK",
        )

    return ReadCase(
        "get_approval_status",
        {"task_id": 1},
        seed_visible,
        seed_hidden,
        lambda _fake, task: task["task_id"] == 1,
        {
            "task_id",
            "task_name",
            "task_completed_at",
            "ticket_reference",
            "approvals",
            "approval_id",
            "approval_scope",
            "approval_type",
            "approval_required_user_id",
            "approval_status",
            "approval_created_by",
            "approval_approved_by",
            "approval_task_id",
            "can_complete",
            "owner_action_required",
        },
        hidden_arguments={"task_id": 901},
        missing_arguments={"task_id": 999999},
        not_applicable={"embedded_seed": "Approvals inherit their task and parent ticket scope."},
    )


def _read_closure_case() -> ReadCase:
    def seed_visible(fake: Any) -> dict[str, Any]:
        return fake.seed_project(project_id=1, project_client_id=0, project_name="Visible project")

    def seed_hidden(fake: Any) -> dict[str, Any]:
        return fake.seed_project(project_id=2, project_client_id=18, project_name="HIDDEN_PROJECT")

    def embedded(fake: Any) -> dict[str, Any]:
        project = seed_visible(fake)
        fake.seed_ticket(
            ticket_id=901,
            ticket_client_id=18,
            ticket_project_id=project["project_id"],
            ticket_subject="HIDDEN_EMBEDDED_SUBJECT",
            ticket_reference="HIDDEN-REF-901",
        )
        return project

    return ReadCase(
        "prepare_project_closure",
        {"project_id": 1},
        seed_visible,
        seed_hidden,
        lambda _fake, project: project["project_id"] == 1,
        {
            "ready",
            "missing",
            "kind",
            "ticket_id",
            "ticket_reference",
            "task_id",
            "approval_id",
            "tickets_checked",
            "tasks_checked",
        },
        hidden_arguments={"project_id": 2},
        missing_arguments={"project_id": 999999},
        embedded_seed=embedded,
        embedded_arguments={"project_id": 1},
        embedded_scopes={"client_ids": [0], "project_ids": [1], "ticket_ids": [1]},
        embedded_hidden_strings=("HIDDEN_EMBEDDED_SUBJECT", "HIDDEN-REF-901"),
        embedded_hidden_numbers=(901,),
    )


@pytest.mark.anyio
async def test_A03_list_tasks_preserves_order_and_approval_states(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        second = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], task_name="Second", task_order=2
        )
        first = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], task_name="First", task_order=1
        )
        approval = kit.fake.seed_approval(
            first["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        result = await kit.call("list_tasks", ticket_id=ticket["ticket_id"])
        assert result.ok
        assert [item["task_id"] for item in result.data["items"]] == [
            first["task_id"],
            second["task_id"],
        ]
        assert result.data["items"][0]["approvals"][0]["approval_id"] == approval["approval_id"]


@pytest.mark.anyio
async def test_A03_list_tasks_and_approval_status_hide_out_of_scope(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [17], "ticket_ids": [701]}
    ) as kit:
        hidden_ticket = kit.fake.seed_ticket(ticket_client_id=18, ticket_project_id=None)
        hidden_task = kit.fake.seed_task(
            task_ticket_id=hidden_ticket["ticket_id"], task_name="SECRET TASK"
        )
        missing_ticket = 999999
        list_hidden = await kit.call("list_tasks", ticket_id=hidden_ticket["ticket_id"])
        list_missing = await kit.call("list_tasks", ticket_id=missing_ticket)
        assert list_hidden.error == list_missing.error
        hidden_status = await kit.call("get_approval_status", task_id=hidden_task["task_id"])
        missing_status = await kit.call("get_approval_status", task_id=999999)
        assert hidden_status.error == missing_status.error
        assert "SECRET TASK" not in repr(hidden_status)


@pytest.mark.anyio
async def test_A03_approval_status_declined_blocks_and_warns(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_prefix="TKT-", ticket_number=47
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        kit.fake.rows["task_approvals"][-1]["approval_status"] = "declined"
        result = await kit.call("get_approval_status", task_id=task["task_id"])
        assert result.ok
        assert result.data["can_complete"] is False
        assert result.data["owner_action_required"] is True
        assert result.warnings == (
            "The owner must settle declined approvals in the ITFlow UI before completing "
            "this task.",
        )


@pytest.mark.anyio
async def test_A03_approval_status_pending_blocks_completion(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_prefix="TKT-", ticket_number=48
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        result = await kit.call("get_approval_status", task_id=task["task_id"])
        assert result.ok
        assert result.data["can_complete"] is False
        assert result.data["owner_action_required"] is False


@pytest.mark.anyio
async def test_A03_prepare_project_closure_reports_visible_blockers(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [17], "project_ids": [1]}
    ) as kit:
        project = kit.fake.seed_project(
            project_id=1, project_client_id=17, project_reference="PRJ-71"
        )
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=project["project_id"], ticket_reference="TKT-8"
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        result = await kit.call("prepare_project_closure", project_id=project["project_id"])
        assert result.ok
        assert result.data["ready"] is False
        assert {item["kind"] for item in result.data["missing"]} == {
            "open_ticket",
            "open_task",
            "pending_approval",
        }
        assert result.data["tickets_checked"] == 1
        assert result.data["tasks_checked"] == 1
        assert result.warnings == (
            "Archived tickets are not checked because ITFlow leaves them out of this view.",
        )


@pytest.mark.anyio
async def test_A03_prepare_project_closure_declined_approval_blocks(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [17], "project_ids": [1]}
    ) as kit:
        project = kit.fake.seed_project(project_id=1, project_client_id=17)
        kit.fake.seed_ticket(
            ticket_id=11, ticket_client_id=17, ticket_project_id=1, ticket_reference="TKT-11"
        )
        task = kit.fake.seed_task(task_id=22, task_ticket_id=11, ticket_client_id=17)
        approval = kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        declined = next(
            row
            for row in kit.fake.rows["task_approvals"]
            if row["approval_id"] == approval["approval_id"]
        )
        declined["approval_status"] = "declined"
        result = await kit.call("prepare_project_closure", project_id=project["project_id"])
        assert result.ok and result.data["ready"] is False
        assert any(item["kind"] == "declined_approval" for item in result.data["missing"])


@pytest.mark.anyio
async def test_A03_prepare_project_closure_enforces_ticket_limit(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [17], "project_ids": [1]}
    ) as kit:
        project = kit.fake.seed_project(project_id=1, project_client_id=17)
        for ticket_id in range(1001, 1102):
            kit.fake.seed_ticket(
                ticket_id=ticket_id,
                ticket_client_id=17,
                ticket_project_id=1,
                ticket_subject=f"Synthetic ticket {ticket_id}",
            )
        result = await kit.call("prepare_project_closure", project_id=project["project_id"])
        assert result.error is not None
        assert result.error.code is ErrorCode.PRECONDITION_FAILED


@pytest.mark.anyio
async def test_A03_prepare_project_closure_empty_project_warns_and_counts_zero(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [0], "project_ids": [1]}
    ) as kit:
        project = kit.fake.seed_project(project_id=1, project_client_id=0)
        result = await kit.call("prepare_project_closure", project_id=project["project_id"])
        assert result.ok
        assert result.data == {
            "ready": True,
            "missing": [],
            "tickets_checked": 0,
            "tasks_checked": 0,
        }
        assert result.warnings == (
            "Archived tickets are not checked because ITFlow leaves them out of this view.",
            "There were no tickets to check.",
        )


@pytest.mark.anyio
async def test_A03_hidden_project_ticket_never_makes_closure_ready(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role=Role.READER, scopes={"client_ids": [17], "project_ids": [1]}
    ) as kit:
        project = kit.fake.seed_project(project_id=1, project_client_id=17)
        hidden = kit.fake.seed_ticket(
            ticket_client_id=18,
            ticket_project_id=project["project_id"],
            ticket_reference="SECRET-22",
        )
        kit.fake.seed_task(
            task_ticket_id=hidden["ticket_id"], ticket_client_id=18, task_name="SECRET"
        )
        result = await kit.call("prepare_project_closure", project_id=project["project_id"])
        assert result.ok
        assert result.data["ready"] is False
        assert result.data["missing"] == []
        assert result.warnings == (
            "Some information is not available with your permissions.",
            "Archived tickets are not checked because ITFlow leaves them out of this view.",
        )
        assert "SECRET" not in repr(result)
        assert not any(
            request["path"] == "tasks/read.php"
            and request["params"].get("ticket_id") == str(hidden["ticket_id"])
            for request in kit.fake.requests
        )


@pytest.mark.anyio
async def test_A03_create_task_replays_once_and_detects_existing_name(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        args = {
            "ticket_id": ticket["ticket_id"],
            "name": "New task",
            "operation_id": "task-create-0001",
        }
        result = await kit.call("create_task", **args)
        replay = await kit.call("create_task", **args)
        assert result.ok and replay.model_dump() == result.model_dump()
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == 1
        assert sum(task["task_name"] == "New task" for task in kit.fake.rows["tasks"]) == 1
        duplicate = await kit.call(
            "create_task",
            ticket_id=ticket["ticket_id"],
            name="New task",
            operation_id="task-create-0002",
        )
        assert duplicate.error is not None and duplicate.error.code == "conflict"


@pytest.mark.anyio
async def test_A03_create_task_duplicate_name_comparison_is_case_sensitive(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], ticket_client_id=17, task_name="Build report"
        )
        result = await kit.call(
            "create_task",
            ticket_id=ticket["ticket_id"],
            name="build report",
            operation_id="case-sensitive-task-001",
        )
        assert result.ok
        assert sum(row.get("task_name") == "build report" for row in kit.fake.rows["tasks"]) == 1


@pytest.mark.anyio
async def test_A03_create_task_refuses_locked_ticket_and_invalid_name_without_post(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_resolved_at="2026-12-01 12:00:00"
        )
        locked = await kit.call(
            "create_task",
            ticket_id=ticket["ticket_id"],
            name="Not added",
            operation_id="locked-task-0001",
        )
        invalid = await kit.call(
            "create_task",
            ticket_id=ticket["ticket_id"],
            name="<unsafe>",
            operation_id="invalid-task-0001",
        )
        assert locked.error is not None
        assert invalid.error is not None
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_update_task_only_sends_changed_fields(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], ticket_client_id=17, task_name="Before"
        )
        result = await kit.call(
            "update_task",
            task_id=task["task_id"],
            name="After",
            estimate_minutes=30,
            operation_id="task-update-0001",
        )
        assert result.ok
        post = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert post["body"] == {
            "task_id": task["task_id"],
            "client_id": 17,
            "task_name": "After",
            "task_completion_estimate": 30,
        }
        noop = await kit.call(
            "update_task", task_id=task["task_id"], name="After", operation_id="task-update-0002"
        )
        assert noop.ok and sum(request["method"] == "POST" for request in kit.fake.requests) == 1


@pytest.mark.anyio
async def test_A03_update_task_completed_task_and_missing_fields_are_refused(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"],
            ticket_client_id=17,
            task_completed_at="2026-12-01 12:00:00",
        )
        completed = await kit.call(
            "update_task",
            task_id=task["task_id"],
            name="No change",
            operation_id="completed-update-001",
        )
        no_fields = await kit.call(
            "update_task", task_id=task["task_id"], operation_id="empty-update-001"
        )
        assert completed.error and completed.error.code is ErrorCode.PRECONDITION_FAILED
        assert no_fields.error and no_fields.error.code is ErrorCode.INVALID_INPUT
        assert len(kit.fake.requests) == 2
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_update_task_rechecks_completion_before_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        authorize = kit.app.policy.authorize_scope
        calls = 0

        def complete_after_prepare(identity: Any, tool: Any, scope: Any) -> None:
            nonlocal calls
            authorize(identity, tool, scope)
            calls += 1
            if calls == 3:
                kit.fake.rows["tasks"][0]["task_completed_at"] = "2026-12-01 12:00:00"

        monkeypatch.setattr(kit.app.policy, "authorize_scope", complete_after_prepare)
        result = await kit.call(
            "update_task",
            task_id=task["task_id"],
            name="Changed",
            operation_id="complete-race-update-001",
        )
        assert result.error and result.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_complete_task_records_internal_evidence_and_completes_once(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_contact_id=5
        )
        task = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], ticket_client_id=17, task_name="Do work"
        )
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Checked the synthetic fixture.",
            operation_id="task-complete-0001",
        )
        assert result.ok
        posts = [request for request in kit.fake.requests if request["method"] == "POST"]
        assert [request["path"] for request in posts] == [
            "ticket_replies/create.php",
            "tasks/complete.php",
        ]
        assert posts[0]["body"]["ticket_reply_type"] == "Internal"
        assert "completed" not in posts[1]["body"]
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_task_names_and_completion_evidence_strip_caller_references(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"], ticket_client_id=17, task_name="Before"
        )
        renamed = await kit.call(
            "update_task",
            task_id=task["task_id"],
            name="After mCp-ReF:attacker-value",
            operation_id="task-ref-strip-update-01",
        )
        assert renamed.ok and renamed.data
        assert renamed.data["task_name"] == "After"
        completed = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Checked evidence MCP-REF:attacker-value",
            operation_id="task-ref-strip-complete-01",
        )
        assert completed.ok and completed.data
        notes = [row["ticket_reply"] for row in kit.fake.rows["ticket_replies"]]
        assert all("attacker-value" not in note for note in notes)
        assert any("MCP-REF:" in note for note in notes)


@pytest.mark.anyio
async def test_A03_complete_task_confirms_complex_evidence_without_warnings(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence='\r\n\t&amp; "quoted"\t🙂\r\n',
            operation_id="task-complex-evidence-0001",
        )
        assert result.ok
        assert result.verification is Verification.VERIFIED
        assert result.warnings == ()


@pytest.mark.anyio
async def test_A03_complete_task_warns_when_stored_evidence_is_different(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        create_reply = kit.fake._replies_create

        def create_reply_with_changed_note(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
            response, status = create_reply(body)
            kit.fake.rows["ticket_replies"][-1]["ticket_reply"] += " changed"
            return response, status

        monkeypatch.setattr(kit.fake, "_replies_create", create_reply_with_changed_note)
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence='\r\n\t&amp; "quoted"\t🙂\r\n',
            operation_id="task-changed-evidence-0001",
        )
        assert result.ok
        assert result.verification is Verification.PENDING
        assert result.warnings == ("ticket_reply: ITFlow stored a different value.",)


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["pending", "declined"])
async def test_A03_complete_task_refuses_pending_or_declined_gate_before_post(
    tmp_path: Path, status: str
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        kit.fake.rows["task_approvals"][-1]["approval_status"] = status
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Evidence",
            operation_id="task-gate-0001",
        )
        assert result.error is not None
        assert len(kit.fake.requests) == 3
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_complete_task_recovers_lost_note_response_without_duplicate_note(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.inject_fault("ticket_replies/create.php", "drop", after=True)
        first = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Recovered evidence",
            operation_id="complete-lost-note-0001",
        )
        assert not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        recovered = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Recovered evidence",
            operation_id="complete-lost-note-0001",
        )
        assert recovered.ok
        posts = [request for request in kit.fake.requests if request["method"] == "POST"]
        assert [request["path"] for request in posts].count("ticket_replies/create.php") == 1
        assert [request["path"] for request in posts].count("tasks/complete.php") == 1
        assert (
            len([r for r in kit.fake.rows["ticket_replies"] if "MCP-REF" in r["ticket_reply"]]) == 1
        )


@pytest.mark.anyio
async def test_A03_complete_task_reconcile_rejects_duplicate_evidence_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.inject_fault("ticket_replies/create.php", "read_timeout")
        args = {
            "task_id": task["task_id"],
            "evidence": "Duplicate fixture evidence",
            "operation_id": "duplicate-note-reconcile-001",
        }
        first = await kit.call("complete_task", **args)
        assert first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        note_body = next(
            request["body"]["ticket_reply"]
            for request in kit.fake.requests
            if request["path"] == "ticket_replies/create.php"
        )
        authorize = kit.app.policy.authorize_scope
        calls = 0

        def add_duplicate_notes_after_prepare(identity: Any, tool: Any, scope: Any) -> None:
            nonlocal calls
            authorize(identity, tool, scope)
            calls += 1
            if calls == 3:
                for _ in range(2):
                    kit.fake.seed_reply(
                        ticket["ticket_id"],
                        ticket_reply=note_body,
                        ticket_reply_type="Internal",
                    )

        monkeypatch.setattr(kit.app.policy, "authorize_scope", add_duplicate_notes_after_prepare)
        posts_before = sum(request["method"] == "POST" for request in kit.fake.requests)
        retry = await kit.call("complete_task", **args)
        assert retry.error and retry.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == posts_before


@pytest.mark.anyio
async def test_A03_create_task_reconcile_rejects_duplicate_name_matches(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        args = {
            "ticket_id": ticket["ticket_id"],
            "name": "Adopted task",
            "operation_id": "duplicate-task-reconcile-001",
        }
        kit.fake.inject_fault("tasks/create.php", "read_timeout")
        first = await kit.call("create_task", **args)
        assert first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        for _ in range(2):
            kit.fake.seed_task(
                task_ticket_id=ticket["ticket_id"],
                ticket_client_id=17,
                task_name="Adopted task",
            )
        posts_before = sum(request["method"] == "POST" for request in kit.fake.requests)
        retry = await kit.call("create_task", **args)
        assert retry.error and retry.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == posts_before


@pytest.mark.anyio
async def test_A03_create_task_reconcile_adopts_single_exact_name_with_warning(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        args = {
            "ticket_id": ticket["ticket_id"],
            "name": "Person-created task",
            "operation_id": "adopt-task-reconcile-001",
        }
        kit.fake.inject_fault("tasks/create.php", "read_timeout")
        first = await kit.call("create_task", **args)
        assert first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        human_task = kit.fake.seed_task(
            task_ticket_id=ticket["ticket_id"],
            ticket_client_id=17,
            task_name="Person-created task",
        )
        post_count = sum(request["method"] == "POST" for request in kit.fake.requests)
        recovered = await kit.call("create_task", **args)
        assert recovered.ok and recovered.entity_id == human_task["task_id"]
        assert recovered.verification is Verification.PENDING
        assert recovered.warnings == (
            "The task was matched by exact name only; verify it in ITFlow.",
        )
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == post_count


@pytest.mark.anyio
async def test_A03_complete_task_rechecks_gate_before_first_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        authorize = kit.app.policy.authorize_scope
        calls = 0

        def add_gate_after_prepare(identity: Any, tool: Any, scope: Any) -> None:
            nonlocal calls
            authorize(identity, tool, scope)
            calls += 1
            if calls == 3:
                kit.fake.seed_approval(
                    task["task_id"],
                    approval_scope="internal",
                    approval_type="specific",
                    approval_required_user_id=2,
                )

        monkeypatch.setattr(kit.app.policy, "authorize_scope", add_gate_after_prepare)
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Evidence",
            operation_id="approval-race-complete-001",
        )
        assert result.error and result.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_request_approval_rechecks_equal_pending_before_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(
        tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}, approver=2
    ) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        authorize = kit.app.policy.authorize_scope
        calls = 0

        def add_equal_pending_after_prepare(identity: Any, tool: Any, scope: Any) -> None:
            nonlocal calls
            authorize(identity, tool, scope)
            calls += 1
            if calls == 3:
                kit.fake.seed_approval(
                    task["task_id"],
                    approval_scope="internal",
                    approval_type="specific",
                    approval_required_user_id=2,
                )

        monkeypatch.setattr(kit.app.policy, "authorize_scope", add_equal_pending_after_prepare)
        result = await kit.call(
            "request_approval",
            task_id=task["task_id"],
            operation_id="approval-race-request-001",
        )
        assert result.error and result.error.code is ErrorCode.CONFLICT
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_A03_complete_refusal_after_evidence_note_does_not_repeat_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        create_reply = kit.fake._replies_create

        def create_reply_then_gate(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
            result = create_reply(body)
            kit.fake.seed_approval(
                task["task_id"],
                approval_scope="internal",
                approval_type="specific",
                approval_required_user_id=2,
            )
            return result

        monkeypatch.setattr(kit.fake, "_replies_create", create_reply_then_gate)
        args = {
            "task_id": task["task_id"],
            "evidence": "Recorded before refusal",
            "operation_id": "complete-refused-after-note-001",
        }
        result = await kit.call("complete_task", **args)
        assert result.error and result.error.code is ErrorCode.UPSTREAM_REJECTED
        notes = [
            row
            for row in kit.fake.rows["ticket_replies"]
            if row.get("ticket_reply_type") == "Internal"
            and "MCP-REF" in row.get("ticket_reply", "")
        ]
        assert len(notes) == 1
        post_count = sum(request["method"] == "POST" for request in kit.fake.requests)
        retry = await kit.call("complete_task", **args)
        assert retry == result
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == post_count
        assert len(notes) == 1


@pytest.mark.anyio
async def test_A03_request_approval_without_config_is_precondition_failed(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        result = await kit.call("request_approval", task_id=1, operation_id="no-approver-0001")
        assert result.error is not None
        assert result.error.code.value == "precondition_failed"
        assert not kit.fake.requests


@pytest.mark.anyio
@pytest.mark.parametrize(("approver", "expected_emailed"), [(1, 0), (2, 1)])
async def test_A03_request_approval_warning_does_not_disclose_email_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approver: int, expected_emailed: int
) -> None:
    async with ToolKit(
        tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}, approver=approver
    ) as kit:
        raw_approval_create = kit.fake._approvals_create
        raw_results: list[int] = []

        def capture_approval_response(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
            response, status = raw_approval_create(body)
            raw_results.append(response["emailed"])
            return response, status

        monkeypatch.setattr(kit.fake, "_approvals_create", capture_approval_response)
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_reference="TKT-18"
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        result = await kit.call(
            "request_approval", task_id=task["task_id"], operation_id=f"approval-{approver}-0001"
        )
        assert result.ok
        assert result.warnings == (
            "Tell the owner that this approval is waiting: ITFlow may not notify them. "
            "It can only be approved in the ITFlow UI. Ticket reference: TKT-18.",
        )
        assert "emailed" not in repr(result).lower()
        assert kit.fake.rows["task_approvals"][-1]["approval_required_user_id"] == approver
        write = next(
            request
            for request in kit.fake.requests
            if request["path"] == "task_approvals/create.php"
        )
        assert write["body"]["approval_scope"] == "internal"
        assert write["body"]["approval_type"] == "specific"
        assert raw_results == [expected_emailed]
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A03_equal_pending_approval_must_match_configured_approver(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}, approver=2
    ) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=None, ticket_prefix="TKT-", ticket_number=57
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=1,
        )
        result = await kit.call(
            "request_approval", task_id=task["task_id"], operation_id="different-approver-001"
        )
        assert result.ok
        assert [row["approval_required_user_id"] for row in kit.fake.rows["task_approvals"]] == [
            1,
            2,
        ]


@pytest.mark.anyio
async def test_A03_list_tasks_shared_read_suite(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        await run_read_suite(_read_task_case(), kit)


@pytest.mark.anyio
async def test_A03_get_approval_status_shared_read_suite(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        await run_read_suite(_read_approval_case(), kit)


@pytest.mark.anyio
async def test_A03_prepare_project_closure_shared_read_suite(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [0], "project_ids": [1], "ticket_ids": [1]},
    ) as kit:
        await run_read_suite(_read_closure_case(), kit)


@pytest.mark.anyio
async def test_A03_create_task_shared_mutation_suite(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": [1], "ticket_ids": [1]},
    ) as kit:
        await run_mutation_suite(_create_case(kit), kit)


@pytest.mark.anyio
async def test_A03_update_task_shared_mutation_suite(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": [1], "ticket_ids": [1]},
    ) as kit:
        await run_mutation_suite(_update_case(kit), kit)


@pytest.mark.anyio
async def test_A03_complete_task_shared_mutation_suite(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.EXECUTOR,
        scopes={"client_ids": [17], "project_ids": [1], "ticket_ids": [1]},
    ) as kit:
        await run_mutation_suite(_complete_case(kit), kit)


@pytest.mark.anyio
async def test_A03_request_approval_shared_mutation_suite(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.EXECUTOR,
        scopes={"client_ids": [17], "project_ids": [1], "ticket_ids": [1]},
        approver=2,
    ) as kit:
        await run_mutation_suite(_approval_case(kit), kit)


@pytest.mark.anyio
async def test_A03_complete_task_confirms_when_itflow_answers_ids_as_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real ITFlow answers every scalar of a read as a string, and the fake answers ids as
    ints, so the verifier compared ``'9'`` against ``9`` and warned on every correct
    completion in production while every test passed (ERR-054). The measurement is the
    whole point of the tool, so a verifier that can never confirm is worse than none.
    """
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        create_reply = kit.fake._replies_create

        def create_reply_with_string_ids(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
            response, status = create_reply(body)
            row = kit.fake.rows["ticket_replies"][-1]
            # Exactly what http://.../ticket_replies/read.php returns.
            row["ticket_reply_ticket_id"] = str(row["ticket_reply_ticket_id"])
            return response, status

        monkeypatch.setattr(kit.fake, "_replies_create", create_reply_with_string_ids)
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Evidence recorded with string identifiers upstream.",
            operation_id="task-string-ids-00001",
        )
        assert result.ok
        assert result.warnings == ()
        assert result.verification is Verification.VERIFIED
