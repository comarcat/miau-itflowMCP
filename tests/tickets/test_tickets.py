from __future__ import annotations

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Verification


@pytest.mark.anyio
async def test_A03_get_ticket_returns_only_internal_notes_without_ticket_urls(tmp_path):
    async with ToolKit(tmp_path, role="reader") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Work package",
            ticket_details="Details",
        )
        kit.fake.seed(
            "ticket_replies",
            ticket_reply_id=1,
            ticket_reply_ticket_id=ticket["ticket_id"],
            ticket_client_id=17,
            ticket_reply_type="Internal",
            ticket_reply="Internal finding",
            ticket_reply_time_worked="00:15:00",
        )
        kit.fake.seed(
            "ticket_replies",
            ticket_reply_id=2,
            ticket_reply_ticket_id=ticket["ticket_id"],
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="Customer content",
        )

        result = await kit.call("get_ticket", ticket_id=701, include_notes=True)

        assert result.ok and result.data
        assert len(result.data["notes"]) == 1
        assert result.data["notes"][0]["ticket_reply"] == "Internal finding"
        assert result.data["notes"][0]["ticket_reply_time_worked"] == "00:15:00"
        rendered = str(result.model_dump(mode="json"))
        assert "ticket_url" not in rendered
        assert "ticket_url_key" not in rendered
        assert "Customer content" not in rendered


@pytest.mark.anyio
async def test_A03_create_work_package_is_nonbillable_private_and_replayable(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        project = kit.fake.seed_project(project_id=71, project_client_id=17)
        kit.fake.seed_client(client_id=17)
        kit.fake.seed_contact(17, contact_id=21, contact_primary=1)
        arguments = {
            "project_id": project["project_id"],
            "subject": "Prepare rollout",
            "details": "Collect the inventory",
            "operation_id": "create-ticket-A03-0001",
            "priority": "High",
            "assigned_to": 999,
        }

        result = await kit.call("create_work_package", **arguments)

        assert result.ok and result.data
        assert result.verification is Verification.PENDING
        assert any("assigned_to" in warning for warning in result.warnings)
        assert any("has_contact" in warning for warning in result.warnings)
        assert result.data["has_contact"] is True
        post = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert post["path"] == "tickets/create.php"
        assert post["body"]["ticket_billable"] == 0
        assert "ticket_status" not in post["body"]
        assert "ticket_notify" not in post["body"]
        assert "MCP-REF:" in post["body"]["ticket_details"]
        replay = await kit.call("create_work_package", **arguments)
        assert replay == result
        assert len([request for request in kit.fake.requests if request["method"] == "POST"]) == 1
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A03_update_preserves_reference_and_checks_expected_version(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Old subject",
            ticket_details="Old details<br>MCP-REF:0123456789abcdef",
            ticket_priority="Low",
        )
        result = await kit.call(
            "update_work_package",
            ticket_id=ticket["ticket_id"],
            operation_id="update-ticket-A03-01",
            subject="New subject",
            details="Replacement details",
            expected_updated_at=ticket["ticket_updated_at"],
        )
        assert result.ok and result.data
        assert result.data["ticket_subject"] == "New subject"
        assert "MCP-REF:0123456789abcdef" in result.data["ticket_details"]
        update = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert update["body"]["ticket_details"].endswith("MCP-REF:0123456789abcdef")
        assert "ticket_project_id" not in update["body"]

        mismatch = await kit.call(
            "update_work_package",
            ticket_id=ticket["ticket_id"],
            operation_id="update-ticket-A03-02",
            subject="Another subject",
            expected_updated_at="2020-01-01 00:00:00",
        )
        assert not mismatch.ok and mismatch.error
        assert mismatch.error.code is ErrorCode.CONFLICT
        assert len([request for request in kit.fake.requests if request["method"] == "POST"]) == 1
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A05_internal_note_and_work_log_are_private_and_exactly_timed(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_subject="Investigate",
            ticket_contact_id=0,
        )
        note = await kit.call(
            "add_internal_note",
            ticket_id=ticket["ticket_id"],
            text="Observed the failure",
            operation_id="add-note-A05-0001",
        )
        assert note.ok and note.data
        work = await kit.call(
            "log_work",
            ticket_id=ticket["ticket_id"],
            summary="Reproduced the issue",
            duration="00:23:41",
            operation_id="log-work-A05-0001",
        )
        assert work.ok and work.data
        assert work.data["ticket_reply_time_worked"] == "00:23:41"
        assert all(
            row["ticket_reply_type"] == "Internal" for row in kit.fake.rows["ticket_replies"]
        )
        assert all("MCP-REF:" in row["ticket_reply"] for row in kit.fake.rows["ticket_replies"])
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A06_report_blocker_changes_status_only_without_contact(tmp_path):
    async with ToolKit(tmp_path, role="executor", status_map={"blocked": 3}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_contact_id=0,
        )
        result = await kit.call(
            "report_blocker",
            ticket_id=ticket["ticket_id"],
            cause="Dependency unavailable",
            impact="Deployment is stopped",
            next_action="Ask the owner to restore access",
            operation_id="report-blocker-A06-01",
        )
        assert result.ok and result.data
        post = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert post["path"] == "ticket_replies/create.php"
        assert post["body"]["ticket_reply_type"] == "Internal"
        assert post["body"]["ticket_status"] == 3
        assert all("Cause:" in row["ticket_reply"] for row in kit.fake.rows["ticket_replies"])
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_report_blocker_with_contact_records_note_without_status(tmp_path):
    async with ToolKit(tmp_path, role="executor", status_map={"blocked": 3}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_contact_id=44,
        )
        result = await kit.call(
            "report_blocker",
            ticket_id=ticket["ticket_id"],
            cause="Waiting for approval",
            impact="Work cannot proceed",
            next_action="Owner to review",
            operation_id="report-blocker-contact-01",
        )
        assert result.ok and result.warnings
        post = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert "ticket_status" not in post["body"]
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_unknown_contact_is_treated_as_contact_for_blocker_status(tmp_path):
    async with ToolKit(tmp_path, role="executor", status_map={"blocked": 3}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_subject="Contact state omitted",
        )
        assert "ticket_contact_id" not in ticket
        result = await kit.call(
            "report_blocker",
            ticket_id=ticket["ticket_id"],
            cause="Waiting for review",
            impact="Deployment paused",
            next_action="Owner to review",
            operation_id="report-blocker-contact-unknown-01",
        )
        assert result.ok
        assert any("could be notified" in warning for warning in result.warnings)
        post = next(request for request in kit.fake.requests if request["method"] == "POST")
        assert "ticket_status" not in post["body"]
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_unknown_contact_blocks_resolution(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Contact state omitted",
        )
        result = await kit.call(
            "resolve_work_package",
            ticket_id=ticket["ticket_id"],
            operation_id="resolve-contact-unknown-01",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert result.data and result.data["blockers"] == [{"type": "contact"}]
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_update_can_clear_assignee_without_pending_verification(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_assigned_to=1,
        )
        result = await kit.call(
            "update_work_package",
            ticket_id=ticket["ticket_id"],
            assigned_to=0,
            operation_id="clear-assignee-A03-01",
        )
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED
        assert result.data["ticket_assigned_to"] is None


@pytest.mark.anyio
async def test_A03_resolve_refuses_contact_tasks_and_pending_approvals_by_id(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_contact_id=44,
        )
        task = kit.fake.seed_task(
            task_id=11,
            task_ticket_id=ticket["ticket_id"],
            ticket_client_id=17,
            task_name="Pending work",
        )
        kit.fake.seed_approval(
            task["task_id"],
            approval_id=12,
            approval_scope="internal",
            approval_type="any",
        )
        result = await kit.call(
            "resolve_work_package",
            ticket_id=ticket["ticket_id"],
            operation_id="resolve-blocked-A03-01",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert result.data and {item["id"] for item in result.data["blockers"]} >= {44, 11, 12}
        assert task["task_id"] == 11
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_succeeds_when_clear_and_rejects_invalid_duration_without_requests(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_contact_id=0,
        )
        result = await kit.call(
            "resolve_work_package",
            ticket_id=ticket["ticket_id"],
            operation_id="resolve-clear-A03-01",
        )
        assert result.ok
        before = len(kit.fake.requests)
        invalid = await kit.call(
            "log_work",
            ticket_id=ticket["ticket_id"],
            summary="Invalid time",
            duration="24:00:01",
            operation_id="invalid-duration-0001",
        )
        assert not invalid.ok and invalid.error
        assert invalid.error.code is ErrorCode.INVALID_INPUT
        assert len(kit.fake.requests) == before


@pytest.mark.anyio
async def test_resolve_declined_approval_is_a_blocker(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(ticket_id=701, ticket_client_id=17, ticket_project_id=71)
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], task_name="Needs approval")
        approval = kit.fake.seed_approval(task["task_id"], approval_status="declined")
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-declined-approval-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert result.data == {
            "blockers": [
                {
                    "type": "approval",
                    "id": approval["approval_id"],
                    "task_id": task["task_id"],
                }
            ]
        }
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_precheck_rejects_task_added_after_prepare(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(ticket_id=701, ticket_client_id=17, ticket_project_id=71)
        api = kit.app.api
        original = api.read_all
        calls = 0

        async def add_task_before_precheck(endpoint, params, *, max_items):
            nonlocal calls
            result = await original(endpoint, params, max_items=max_items)
            if endpoint.value == "tasks/read.php":
                calls += 1
                if calls == 1:
                    kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], task_name="New blocker")
            return result

        api.read_all = add_task_before_precheck
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-precheck-task-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert result.data and result.data["blockers"][0]["type"] == "task"
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_precheck_rejects_ticket_resolved_after_prepare(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(ticket_id=701, ticket_client_id=17, ticket_project_id=71)
        api = kit.app.api
        original = api.read
        calls = 0

        async def resolve_before_precheck(endpoint, params):
            nonlocal calls
            result = await original(endpoint, params)
            if endpoint.value == "tickets/read.php":
                calls += 1
                if calls == 1:
                    ticket["ticket_resolved_at"] = "2026-12-11 12:00:00"
            return result

        api.read = resolve_before_precheck
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-precheck-resolved-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.CONFLICT
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_blocker_precheck_conflicts_if_contact_appears(tmp_path):
    async with ToolKit(tmp_path, role="executor", status_map={"blocked": 3}) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=0, ticket_project_id=0, ticket_contact_id=0
        )
        api = kit.app.api
        original = api.read
        calls = 0

        async def add_contact_before_precheck(endpoint, params):
            nonlocal calls
            result = await original(endpoint, params)
            if endpoint.value == "tickets/read.php":
                calls += 1
                if calls == 1:
                    ticket["ticket_contact_id"] = 55
            return result

        api.read = add_contact_before_precheck
        result = await kit.call(
            "report_blocker", ticket_id=701, cause="cause", impact="impact",
            next_action="action", operation_id="blocker-precheck-contact-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.CONFLICT
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_report_blocker_refuses_resolved_ticket(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_resolved_at="2026-12-11 12:00:00",
        )
        result = await kit.call(
            "report_blocker", ticket_id=701, cause="cause", impact="impact",
            next_action="action", operation_id="blocker-resolved-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_multiple_matching_notes_reconcile_as_conflict(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        ticket = kit.fake.seed_ticket(ticket_id=701, ticket_client_id=0, ticket_project_id=0)
        kit.fake.inject_fault("ticket_replies/create.php", "drop", after=True)
        args = {
            "ticket_id": 701,
            "text": "Keep this private",
            "operation_id": "note-duplicate-ref-01",
        }
        first = await kit.call("add_internal_note", **args)
        assert first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        duplicate = dict(kit.fake.rows["ticket_replies"][0])
        duplicate["ticket_reply_id"] = 0
        kit.fake.seed(
            "ticket_replies",
            **{key: value for key, value in duplicate.items() if key != "ticket_reply_id"},
        )
        second = await kit.call("add_internal_note", **args)
        assert not second.ok and second.error
        assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert "Several internal notes" in second.error.message
        assert len([row for row in kit.fake.requests if row["method"] == "POST"]) == 1


@pytest.mark.anyio
async def test_hidden_project_and_missing_project_have_identical_errors(tmp_path):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        scopes={"client_ids": [17, 18], "project_ids": [71], "ticket_ids": [701]},
    ) as kit:
        project = kit.fake.seed_project(
            project_id=88,
            project_client_id=18,
            project_name="Hidden project",
        )
        assert project["project_id"] == 88
        hidden = await kit.call(
            "create_work_package",
            project_id=88,
            subject="Secret project ticket",
            details="Secret details",
            operation_id="hidden-project-0001",
        )
        missing = await kit.call(
            "create_work_package",
            project_id=999,
            subject="Secret project ticket",
            details="Secret details",
            operation_id="missing-project-0001",
        )
        assert hidden.model_dump(exclude={"operation_id"}) == missing.model_dump(
            exclude={"operation_id"}
        )
        assert hidden.error and hidden.error.code is ErrorCode.NOT_FOUND


@pytest.mark.anyio
async def test_ticket_mutations_reconcile_lost_post_without_duplicate(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_contact_id=0,
        )
        kit.fake.inject_fault("ticket_replies/create.php", "drop", after=True)
        args = {
            "ticket_id": ticket["ticket_id"],
            "text": "One note after a lost response",
            "operation_id": "lost-note-A05-0001",
        }
        first = await kit.call("add_internal_note", **args)
        assert not first.ok and first.error
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        first_posts = len([row for row in kit.fake.requests if row["method"] == "POST"])
        second = await kit.call("add_internal_note", **args)
        assert second.ok
        assert len([row for row in kit.fake.requests if row["method"] == "POST"]) == first_posts
        assert len(kit.fake.rows["ticket_replies"]) == 1
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_invalid_ticket_values_fail_before_upstream_request(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        baseline = len(kit.fake.requests)
        invalid = await kit.call(
            "log_work",
            ticket_id=701,
            summary="Model runtime is not a work log",
            duration="00:00:00",
            operation_id="invalid-duration-0002",
        )
        assert not invalid.ok and invalid.error
        assert invalid.error.code is ErrorCode.INVALID_INPUT
        assert len(kit.fake.requests) == baseline
