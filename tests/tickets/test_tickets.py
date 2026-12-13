from __future__ import annotations

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.entities import Ticket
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
        kit.fake.seed_client(client_id=17)
        project = kit.fake.seed_project(project_id=71, project_client_id=17)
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
async def test_ticket_details_are_escaped_and_caller_references_are_removed(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        kit.fake.seed_client(client_id=17)
        project = kit.fake.seed_project(project_id=71, project_client_id=17)
        details = "First line\nsecond &amp; line MCP-REF:aaaaaaaaaaaaaaaa"
        created = await kit.call(
            "create_work_package",
            project_id=project["project_id"],
            subject="Escaping",
            details=details,
            operation_id="details-escape-create-01",
        )
        assert created.ok and created.data
        assert created.verification is Verification.VERIFIED
        sent = next(
            row["body"]["ticket_details"] for row in kit.fake.requests if row["method"] == "POST"
        )
        assert "First line<br>second &amp;amp; line" in sent
        assert "MCP-REF:aaaaaaaaaaaaaaaa" not in sent
        assert "MCP-REF:" in created.data["ticket_details"]
        ticket_id = created.data["ticket_id"]
        changed = await kit.call(
            "update_work_package",
            ticket_id=ticket_id,
            details="Replacement & value\nMCP-REF:bbbbbbbbbbbbbbbb",
            operation_id="details-escape-update-01",
        )
        assert changed.ok and changed.data
        assert changed.verification is Verification.VERIFIED
        assert "Replacement & value" in changed.data["ticket_details"]
        assert "MCP-REF:bbbbbbbbbbbbbbbb" not in changed.data["ticket_details"]
        assert "MCP-REF:" in changed.data["ticket_details"]


@pytest.mark.anyio
async def test_internal_note_normalizes_line_breaks_and_strips_caller_reference(tmp_path):
    async with ToolKit(tmp_path, role="executor", scopes={"client_ids": [0, 17, 18]}) as kit:
        kit.fake.seed_ticket(ticket_id=701, ticket_client_id=0, ticket_project_id=0)
        result = await kit.call(
            "add_internal_note",
            ticket_id=701,
            text="\r\nfirst\r\nsecond\nMCP-REF:cccccccccccccccc",
            operation_id="note-normalize-reference-01",
        )
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED
        assert result.data["ticket_reply"].startswith("first\nsecond")
        assert "MCP-REF:cccccccccccccccc" not in result.data["ticket_reply"]
        assert "MCP-REF:" in result.data["ticket_reply"]


@pytest.mark.anyio
async def test_log_and_blocker_normalize_lines_and_remove_caller_references(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        work = await kit.call(
            "log_work",
            ticket_id=701,
            summary="\r\nfirst\r\nsecond MCP-REF:dddddddddddddddd",
            duration="00:10:00",
            operation_id="log-normalize-reference-01",
        )
        blocker = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="\r\ncause MCP-REF:eeeeeeeeeeeeeeee",
            impact="impact\r\nline",
            next_action="action",
            operation_id="blocker-normalize-reference-01",
        )
        assert work.ok and work.data and work.verification is Verification.VERIFIED
        assert work.data["ticket_reply"].startswith("first\nsecond")
        assert "MCP-REF:dddddddddddddddd" not in work.data["ticket_reply"]
        assert blocker.ok and blocker.data and blocker.verification is Verification.VERIFIED
        assert blocker.data["ticket_reply"].startswith("Cause: cause")
        assert "MCP-REF:eeeeeeeeeeeeeeee" not in blocker.data["ticket_reply"]


@pytest.mark.anyio
async def test_get_ticket_rechecks_reply_type_locally(tmp_path):
    async with ToolKit(tmp_path, role="reader") as kit:
        kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        api = kit.app.api
        original = api.read_all

        async def return_public_reply(endpoint, params, *, max_items):
            rows = await original(endpoint, params, max_items=max_items)
            if endpoint.value == "ticket_replies/read.php":
                rows.append(
                    {
                        "ticket_reply_id": 999,
                        "ticket_reply_ticket_id": 701,
                        "ticket_client_id": 17,
                        "ticket_reply_type": "Public",
                        "ticket_reply": "must not leak",
                        "ticket_reply_time_worked": "00:00:00",
                    }
                )
            return rows

        api.read_all = return_public_reply
        result = await kit.call("get_ticket", ticket_id=701, include_notes=True)
        assert result.ok and result.data
        assert result.data["notes"] == []
        assert "must not leak" not in str(result.model_dump(mode="json"))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "text",
    [
        "first\r\nsecond",
        "\nleading and trailing\n",
        "a &amp; b",
        "quotes \"double\" and 'single'",
        "emoji 🐬",
        "less < than",
    ],
)
async def test_note_log_and_blocker_text_round_trips_without_warnings(tmp_path, text):
    async with ToolKit(
        tmp_path,
        role="executor",
        status_map={"blocked": 3},
        scopes={"client_ids": [0, 17, 18]},
    ) as kit:
        kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=0, ticket_project_id=0, ticket_contact_id=0
        )
        results = []
        results.append(
            await kit.call(
                "add_internal_note",
                ticket_id=701,
                text=text,
                operation_id="roundtrip-note-" + str(abs(hash(text))),
            )
        )
        results.append(
            await kit.call(
                "log_work",
                ticket_id=701,
                summary=text,
                duration="00:01:00",
                operation_id="roundtrip-log-" + str(abs(hash(text))),
            )
        )
        results.append(
            await kit.call(
                "report_blocker",
                ticket_id=701,
                cause=text,
                impact="impact",
                next_action="action",
                operation_id="roundtrip-blocker-" + str(abs(hash(text))),
            )
        )
        for result in results:
            assert result.ok and result.data
            assert result.verification is Verification.VERIFIED
            assert result.warnings == ()


@pytest.mark.anyio
async def test_reply_verification_detects_a_real_stored_text_difference(tmp_path):
    async with ToolKit(tmp_path, role="executor") as kit:
        kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        original = kit.fake._replies_create

        def change_saved_text(body):
            response, status = original(body)
            saved = kit.fake.rows["ticket_replies"][-1]
            reference = saved["ticket_reply"].split("MCP-REF:")[-1]
            saved["ticket_reply"] = "changed stored content<br>MCP-REF:" + reference
            return response, status

        kit.fake._replies_create = change_saved_text
        result = await kit.call(
            "add_internal_note",
            ticket_id=701,
            text="intended content",
            operation_id="note-real-text-difference-01",
        )
        assert result.ok and result.data
        assert result.verification is Verification.PENDING
        assert any(warning.startswith("text:") for warning in result.warnings)


@pytest.mark.anyio
async def test_blocker_status_is_not_changed_for_a_ticket_with_ccs(tmp_path):
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=0, ticket_project_id=0, ticket_contact_id=0
        )
        kit.fake.seed_ticket_cc(ticket["ticket_id"], ticket_cc_email="outside@example.invalid")
        result = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-cc-safety-01",
        )
        assert result.ok and any("recipients" in warning for warning in result.warnings)
        post = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert "ticket_status" not in post["body"]
        assert "outside@example.invalid" not in str(result.model_dump(mode="json"))
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_blocker_client_guard_prevents_email_to_update_subscribers(tmp_path):
    async with ToolKit(tmp_path, role="executor", status_map={"blocked": 3}) as kit:
        kit.fake.seed_client(client_id=17)
        kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_contact_id=0,
        )
        kit.fake.seed_contact(
            17,
            contact_id=78,
            contact_primary=1,
            contact_company_ticket_emails="all",
        )
        result = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-colleague-notification-01",
        )
        assert result.ok and result.warnings
        post = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert "ticket_status" not in post["body"]
        assert not any(
            event["source"] == "ticket_status_change" for event in kit.fake.customer_events
        )
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
@pytest.mark.parametrize("ticket_ccs", [None, "", {}, "x", [None]])
async def test_odd_ticket_ccs_fail_closed_for_status_change(tmp_path, ticket_ccs):
    async with ToolKit(
        tmp_path,
        role="executor",
        status_map={"blocked": 3},
        scopes={"client_ids": [0, 17, 18]},
    ) as kit:
        kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_contact_id=0,
        )
        api = kit.app.api
        original = api.read

        async def odd_ccs(endpoint, params):
            rows = await original(endpoint, params)
            if endpoint.value == "tickets/read.php" and rows:
                if ticket_ccs is None:
                    rows[0].pop("ticket_ccs", None)
                else:
                    rows[0]["ticket_ccs"] = ticket_ccs
            return rows

        api.read = odd_ccs
        row: dict[str, object] = {
            "ticket_id": 701,
            "ticket_subject": "Internal ticket",
            "ticket_client_id": 0,
            "ticket_project_id": 0,
        }
        if ticket_ccs is not None:
            row["ticket_ccs"] = ticket_ccs
        assert Ticket.from_api(row).has_ccs is not False
        result = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-odd-ccs-" + str(abs(hash(repr(ticket_ccs)))),
        )
        assert result.ok and result.warnings
        post = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert "ticket_status" not in post["body"]
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_update_work_package_escapes_html_details(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Literal markup",
            ticket_details="old",
            ticket_contact_id=0,
        )
        result = await kit.call(
            "update_work_package",
            ticket_id=ticket["ticket_id"],
            details="<b>literal text</b>",
            operation_id="update-html-details-01",
        )
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED
        assert result.data["ticket_details"] == "<b>literal text</b>"
        update = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert update["body"]["ticket_details"] == "&lt;b&gt;literal text&lt;/b&gt;"


@pytest.mark.anyio
async def test_blocker_precheck_conflicts_if_cc_appears(tmp_path):
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=0, ticket_project_id=0, ticket_contact_id=0
        )
        api = kit.app.api
        original = api.read
        calls = 0

        async def add_cc_before_precheck(endpoint, params):
            nonlocal calls
            result = await original(endpoint, params)
            if endpoint.value == "tickets/read.php":
                calls += 1
                if calls == 1:
                    kit.fake.seed_ticket_cc(
                        ticket["ticket_id"], ticket_cc_email="outside@example.invalid"
                    )
            return result

        api.read = add_cc_before_precheck
        result = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-cc-race-01",
        )
        assert not result.ok and result.error and result.error.code is ErrorCode.CONFLICT
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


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
    async with ToolKit(tmp_path, role="executor", scopes={"client_ids": [0, 17, 18]}) as kit:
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
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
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
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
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
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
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
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        task = kit.fake.seed_task(task_ticket_id=ticket["ticket_id"], task_name="Needs approval")
        approval = kit.fake.seed_approval(
            task["task_id"],
            approval_scope="internal",
            approval_type="any",
            approval_status="declined",
        )
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-declined-approval-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert (
            result.data
            and {
                "type": "approval",
                "id": approval["approval_id"],
                "task_id": task["task_id"],
            }
            in result.data["blockers"]
        )
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_precheck_rejects_task_added_after_prepare(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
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
async def test_resolve_fails_closed_for_task_with_unavailable_scope(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        api = kit.app.api
        original = api.read_all

        async def return_hidden_task(endpoint, params, *, max_items):
            rows = await original(endpoint, params, max_items=max_items)
            if endpoint.value == "tasks/read.php":
                rows.append(
                    {
                        "task_id": 909,
                        "task_name": "Hidden task marker",
                        "task_ticket_id": ticket["ticket_id"],
                        "ticket_client_id": 18,
                        "task_completed_at": None,
                        "approvals": [],
                    }
                )
            return rows

        api.read_all = return_hidden_task
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-hidden-task-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert "not available" in result.error.message
        assert not result.data or "Hidden task marker" not in str(result.data)
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_precheck_fails_closed_for_task_with_unavailable_scope(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
        api = kit.app.api
        original = api.read_all
        calls = 0

        async def return_hidden_task_at_precheck(endpoint, params, *, max_items):
            nonlocal calls
            rows = await original(endpoint, params, max_items=max_items)
            if endpoint.value == "tasks/read.php":
                calls += 1
                if calls == 2:
                    rows.append(
                        {
                            "task_id": 910,
                            "task_name": "Hidden task precheck marker",
                            "task_ticket_id": ticket["ticket_id"],
                            "ticket_client_id": 18,
                            "task_completed_at": None,
                            "approvals": [],
                        }
                    )
            return rows

        api.read_all = return_hidden_task_at_precheck
        result = await kit.call(
            "resolve_work_package", ticket_id=701, operation_id="resolve-hidden-task-precheck-01"
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert "not available" in result.error.message
        assert not result.data or "Hidden task precheck marker" not in str(result.data)
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_resolve_precheck_rejects_ticket_resolved_after_prepare(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        ticket = kit.fake.seed_ticket(
            ticket_id=701, ticket_client_id=17, ticket_project_id=71, ticket_contact_id=0
        )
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
    async with ToolKit(
        tmp_path, role="executor", status_map={"blocked": 3}, scopes={"client_ids": [0, 17, 18]}
    ) as kit:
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
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-precheck-contact-01",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.CONFLICT
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_report_blocker_refuses_resolved_ticket(tmp_path):
    async with ToolKit(tmp_path, role="executor", scopes={"client_ids": [0, 17, 18]}) as kit:
        kit.fake.seed_ticket(
            ticket_id=701,
            ticket_client_id=0,
            ticket_project_id=0,
            ticket_resolved_at="2026-12-11 12:00:00",
        )
        result = await kit.call(
            "report_blocker",
            ticket_id=701,
            cause="cause",
            impact="impact",
            next_action="action",
            operation_id="blocker-resolved-01",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_multiple_matching_notes_reconcile_as_conflict(tmp_path):
    async with ToolKit(tmp_path, role="executor", scopes={"client_ids": [0, 17, 18]}) as kit:
        kit.fake.seed_ticket(ticket_id=701, ticket_client_id=0, ticket_project_id=0)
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
        assert "human review is required" in second.error.message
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


@pytest.mark.anyio
async def test_A03_work_package_is_created_in_a_phase_and_can_be_moved_out(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        kit.fake.seed_client(client_id=17)
        project = kit.fake.seed_project(project_id=71, project_client_id=17)
        for phase_id, name in ((1, "Definition"), (2, "Build")):
            kit.fake.seed(
                "project_phases",
                project_phase_id=phase_id,
                project_phase_project_id=project["project_id"],
                project_phase_name=name,
            )

        created = await kit.call(
            "create_work_package",
            project_id=project["project_id"],
            subject="Phased work",
            details="Body",
            operation_id="phase-create-000001",
            phase_id=1,
        )

        assert created.ok and created.data
        assert created.verification is Verification.VERIFIED
        assert created.data["ticket_project_phase_id"] == 1
        post = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert post["body"]["ticket_project_phase_id"] == 1

        moved = await kit.call(
            "update_work_package",
            ticket_id=created.data["ticket_id"],
            operation_id="phase-update-000001",
            phase_id=2,
        )
        assert moved.ok and moved.data
        assert moved.verification is Verification.VERIFIED
        assert moved.data["ticket_project_phase_id"] == 2

        cleared = await kit.call(
            "update_work_package",
            ticket_id=created.data["ticket_id"],
            operation_id="phase-update-000002",
            phase_id=0,
        )
        assert cleared.ok and cleared.data
        assert cleared.verification is Verification.VERIFIED
        assert cleared.data["ticket_project_phase_id"] is None


@pytest.mark.anyio
async def test_A03_a_phase_of_another_project_is_refused_without_writing(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        kit.fake.seed_client(client_id=17)
        project = kit.fake.seed_project(project_id=71, project_client_id=17)
        other = kit.fake.seed_project(project_id=72, project_client_id=17)
        kit.fake.seed(
            "project_phases",
            project_phase_id=5,
            project_phase_project_id=other["project_id"],
            project_phase_name="Elsewhere",
        )

        refused = await kit.call(
            "create_work_package",
            project_id=project["project_id"],
            subject="Wrong phase",
            details="Body",
            operation_id="phase-refusal-00001",
            phase_id=5,
        )

        assert not refused.ok and refused.error is not None
        assert refused.error.code is ErrorCode.UPSTREAM_REJECTED
        assert refused.verification is Verification.NOT_APPLICABLE
        assert kit.fake.rows["tickets"] == []
