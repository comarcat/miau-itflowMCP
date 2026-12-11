from __future__ import annotations

from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.models import Role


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
        assert result.warnings == ("Some information is not available with your permissions.",)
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
async def test_A03_complete_task_refuses_pending_gate_before_post(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=None)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], ticket_client_id=17)
        kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="specific",
            approval_required_user_id=2,
        )
        result = await kit.call(
            "complete_task",
            task_id=task["task_id"],
            evidence="Evidence",
            operation_id="task-gate-0001",
        )
        assert result.error is not None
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
        assert first.ok
        posts = [request for request in kit.fake.requests if request["method"] == "POST"]
        assert [request["path"] for request in posts].count("ticket_replies/create.php") == 1
        assert [request["path"] for request in posts].count("tasks/complete.php") == 1
        assert len([r for r in kit.fake.rows["ticket_replies"] if "MCP-REF" in r["ticket_reply"]]) == 1


@pytest.mark.anyio
async def test_A03_request_approval_without_config_is_precondition_failed(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}) as kit:
        result = await kit.call(
            "request_approval", task_id=1, operation_id="no-approver-0001"
        )
        assert result.error is not None
        assert result.error.code.value == "precondition_failed"
        assert not kit.fake.requests


@pytest.mark.anyio
@pytest.mark.parametrize("approver", [1, 2])
async def test_A03_request_approval_warning_does_not_disclose_email_result(
    tmp_path: Path, approver: int
) -> None:
    async with ToolKit(
        tmp_path, role=Role.EXECUTOR, scopes={"client_ids": [17]}, approver=approver
    ) as kit:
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
            "It can only be approved in the ITFlow UI.",
        )
        assert "emailed" not in repr(result.data).lower()
        assert kit.fake.rows["task_approvals"][-1]["approval_required_user_id"] == approver
        write = next(
            request
            for request in kit.fake.requests
            if request["path"] == "task_approvals/create.php"
        )
        assert write["body"]["approval_scope"] == "internal"
        assert write["body"]["approval_type"] == "specific"
        kit.fake.assert_no_customer_contact()
