from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.toolkit import MutationCase, ToolKit
from tests.toolkit.checks import (
    definitive_rejection,
    forbidden_roles,
    out_of_scope_equals_missing,
    payload_mismatch,
    read_only,
    replay,
)

from miautrix_itflow_mcp.models import Role


class _InternalProjectKit(ToolKit):
    """Temporary allowlist override; remove after the toolkit exposes adjustable IDs."""

    def _settings(self, base_url: str) -> Any:
        settings = super()._settings(base_url)
        return replace(settings, allowed_client_ids=frozenset({0, 17, 18}))


@pytest.mark.anyio
async def test_A02_internal_project_creation_is_scoped_and_verified(tmp_path: Path) -> None:
    async with _InternalProjectKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [0, 17, 18]},
    ) as kit:
        result = await kit.call(
            "create_project",
            project_name="Internal project",
            client_id=0,
            operation_id="a02-internal-project",
            description="Test project",
        )
        assert result.ok
        assert result.entity_id is not None
        assert result.data is not None
        assert result.data["project_client_id"] == 0
        assert "MCP-REF:" in result.data["project_description"]
        assert len(kit.fake.requests) == 2  # one POST and one verification read
        posts = [request for request in kit.fake.requests if request["method"] == "POST"]
        assert len(posts) == 1
        assert posts[0]["body"]["client_id"] == 0
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A02_project_creation_requires_real_client_and_never_posts_invalid_input(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17, 18]},
    ) as kit:
        result = await kit.call(
            "create_project",
            project_name="No client",
            client_id=17,
            operation_id="a02-missing-client",
        )
        assert not result.ok and result.error is not None
        assert result.error.code == "not_found"
        assert not any(request["method"] == "POST" for request in kit.fake.requests)
        request_count = len(kit.fake.requests)
        bad = await kit.call(
            "create_project",
            project_name="<script>",
            client_id=17,
            operation_id="a02-invalid-name",
        )
        assert not bad.ok and bad.error is not None
        assert bad.error.code == "invalid_input"
        assert len(kit.fake.requests) == request_count
        assert not any(request["method"] == "POST" for request in kit.fake.requests)
        kit.fake.seed_client(17, name="Client 17")
        created = await kit.call(
            "create_project",
            project_name="Client project",
            client_id=17,
            operation_id="a02-client-project",
            start="2026-01-01",
            due="2026-02-01",
            budget_hours=12.5,
        )
        assert created.ok and created.verification.value == "verified"
        assert created.data is not None and created.data["project_client_id"] == 17
        assert kit.fake.requests[-2]["method"] == "POST"
        assert kit.fake.requests[-2]["body"]["client_id"] == 17
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A04_update_verifies_fields_and_replay_does_not_post_twice(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        project = kit.fake.seed_project(project_client_id=17, project_name="Before")
        arguments = {
            "project_id": project["project_id"],
            "operation_id": "a04-update-project",
            "project_name": "After",
            "start": "2026-01-15",
            "budget_hours": 40.0,
        }
        result = await kit.call("update_project", **arguments)
        assert result.ok and result.verification.value == "verified"
        replay = await kit.call("update_project", **arguments)
        assert replay.ok
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == 1
        assert result.data is not None
        assert result.data["project_name"] == "After"
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_A09_project_stats_keep_tickets_and_tasks_distinct_and_use_api_values(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        project = kit.fake.seed_project(
            project_client_id=17,
            project_name="Progress",
            project_start="2026-01-01",
            project_due="2026-12-01",
            project_budget_hours=12.5,
        )
        kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=project["project_id"])
        project_result = await kit.call("get_project", project_id=project["project_id"])
        status = await kit.call("get_project_status", project_id=project["project_id"])
        tickets = await kit.call("list_project_tickets", project_id=project["project_id"])
        assert project_result.ok and project_result.data is not None
        assert project_result.data["tickets"][0]["ticket_id"] > 0
        assert "ticket_details" not in project_result.data["tickets"][0]
        assert status.ok and status.data is not None
        stats = status.data["stats"]
        assert stats["tickets"] == 1
        assert stats["tasks"] == 0
        assert stats["seconds"] == 0
        assert status.data["project_budget_hours"] == 12.5
        assert tickets.ok and tickets.data == {"items": project_result.data["tickets"]}


@pytest.mark.anyio
async def test_project_status_filters_and_search_only_narrow_results(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        kit.fake.seed_project(project_client_id=17, project_name="Open Visible")
        kit.fake.seed_project(
            project_client_id=17,
            project_name="Completed Visible",
            project_completed_at="2026-05-01 00:00:00",
        )
        kit.fake.seed_project(
            project_client_id=17,
            project_name="Archived Visible",
            project_archived_at="2026-06-01 00:00:00",
        )
        kit.fake.seed_project(project_client_id=17, project_name="Open Other")
        opened = await kit.call("list_projects", status="open", search="visible")
        completed = await kit.call("list_projects", status="completed")
        archived = await kit.call("list_projects", status="archived")
        all_projects = await kit.call("list_projects", status="all")
        assert opened.ok and [item["project_name"] for item in opened.data["items"]] == [
            "Open Visible"
        ]
        assert completed.ok and [item["project_name"] for item in completed.data["items"]] == [
            "Completed Visible"
        ]
        assert archived.ok and [item["project_name"] for item in archived.data["items"]] == [
            "Archived Visible"
        ]
        assert all_projects.ok and len(all_projects.data["items"]) == 4


@pytest.mark.anyio
async def test_update_refuses_completed_archived_and_supports_explicit_clears(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        completed = kit.fake.seed_project(
            project_client_id=17, project_completed_at="2026-05-01 00:00:00"
        )
        archived = kit.fake.seed_project(
            project_client_id=17, project_archived_at="2026-06-01 00:00:00"
        )
        for row in (completed, archived):
            blocked = await kit.call(
                "update_project",
                project_id=row["project_id"],
                operation_id=f"blocked-project-{row['project_id']}",
                project_name="Blocked",
            )
            assert not blocked.ok and blocked.error is not None
            assert blocked.error.code == "precondition_failed"
        assert not any(request["method"] == "POST" for request in kit.fake.requests)
        active = kit.fake.seed_project(
            project_client_id=17,
            project_start="2026-01-01",
            project_due="2026-12-01",
            project_budget_hours=30.0,
        )
        cleared = await kit.call(
            "update_project",
            project_id=active["project_id"],
            operation_id="clear-project-fields-001",
            start="",
            due="",
            clear_budget=True,
        )
        assert cleared.ok and cleared.verification.value == "verified"
        assert cleared.data is not None
        assert cleared.data["project_start"] is None
        assert cleared.data["project_due"] is None
        assert cleared.data["project_budget_hours"] is None


@pytest.mark.anyio
async def test_apply_template_prechecks_existing_tickets_and_never_contacts_customer(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        project = kit.fake.seed_project(project_client_id=17)
        kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=project["project_id"])
        kit.fake.seed_project_template(401, ticket_count=1)
        result = await kit.call(
            "apply_project_template",
            project_id=project["project_id"],
            template_id=401,
            operation_id="template-conflict-001",
        )
        assert not result.ok and result.error is not None
        assert result.error.code == "conflict"
        assert not any(request["method"] == "POST" for request in kit.fake.requests)
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_contact_project_template_is_refused_before_post(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17, project_contact_id=5)
        result = await kit.call(
            "apply_project_template",
            project_id=project["project_id"],
            template_id=401,
            operation_id="template-contact-001",
        )
        assert not result.ok and result.error is not None
        assert result.error.code == "precondition_failed"
        assert not any(request["method"] == "POST" for request in kit.fake.requests)
        kit.fake.assert_no_customer_contact()


def _create_case() -> MutationCase:
    return MutationCase(
        "create_project",
        {
            "project_name": "Mutation Project",
            "client_id": 17,
            "operation_id": "project-create-case-001",
        },
        1,
        lambda fake: fake.seed_client(17, name="Client 17"),
        lambda fake, _seed: sum(
            p["project_name"] == "Mutation Project" for p in fake.rows["projects"]
        ),
    )


def _update_case() -> MutationCase:
    return MutationCase(
        "update_project",
        {
            "project_id": 1,
            "operation_id": "project-update-case-001",
            "project_name": "Mutation Updated",
        },
        1,
        lambda fake: fake.seed_project(project_client_id=17, project_id=1),
        lambda fake, _seed: sum(
            p["project_name"] == "Mutation Updated" for p in fake.rows["projects"]
        ),
    )


def _template_case() -> MutationCase:
    return MutationCase(
        "apply_project_template",
        {"project_id": 1, "template_id": 101, "operation_id": "project-template-case-001"},
        1,
        lambda fake: fake.seed_project(project_client_id=17, project_id=1),
        lambda fake, _seed: len(fake.rows["tickets"]),
    )


@pytest.mark.anyio
@pytest.mark.parametrize("case_factory", [_create_case, _update_case])
async def test_project_mutation_shared_guarantees(tmp_path: Path, case_factory: Any) -> None:
    case = case_factory()
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17]},
    ) as kit:
        await replay(kit, case)
        assert case.effect(kit.fake, None) == 1


@pytest.mark.anyio
async def test_project_creation_role_readonly_and_rejection_guards(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17]},
    ) as kit:
        case = _create_case()
        await forbidden_roles(kit, case, {Role.ORCHESTRATOR, Role.OWNER})
        kit.role = Role.ORCHESTRATOR
        await kit.reopen()
        await read_only(kit, case)
        kit.read_only = False
        await kit.reopen()
        await definitive_rejection(kit, case, "projects/create.php")
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_creation_payload_mismatch_does_not_post_again(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17]},
    ) as kit:
        await payload_mismatch(kit, _create_case(), {"project_name": "Changed payload"})
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_update_connect_failure_is_retryable_and_posts_once_per_attempt(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17]},
    ) as kit:
        case = _update_case()
        from tests.toolkit.checks import uncertain_retry

        await uncertain_retry(kit, case, "projects/update.php", after=False)
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_update_scope_mismatch_and_uncertain_reconciliation(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        case = _update_case()
        case.seed(kit.fake)
        await out_of_scope_equals_missing(
            kit,
            case,
            scope_arg="project_id",
            missing_value=997,
            hidden_value=kit.fake.seed_project(project_client_id=18, project_id=18)["project_id"],
        )
        await kit.reopen()
        result = await kit.call(
            "update_project",
            project_id=1,
            operation_id="project-update-uncertain-1",
            project_name="Recovered Update",
        )
        assert result.ok
        posts_before = sum(request["method"] == "POST" for request in kit.fake.requests)
        kit.fake.inject_fault("projects/update.php", "drop", after=True)
        uncertain = await kit.call(
            "update_project",
            project_id=1,
            operation_id="project-update-uncertain-2",
            project_name="Recovered After Commit",
        )
        assert not uncertain.ok and uncertain.error is not None
        assert uncertain.error.code == "outcome_unknown"
        recovered = await kit.call(
            "update_project",
            project_id=1,
            operation_id="project-update-uncertain-2",
            project_name="Recovered After Commit",
        )
        assert recovered.ok
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == posts_before + 1
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_template_uncertain_response_requires_human_review(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        case = _template_case()
        case.seed(kit.fake)
        kit.fake.inject_fault("projects/apply_template.php", "drop", after=True)
        first = await kit.call("apply_project_template", **case.arguments)
        assert not first.ok and first.error is not None
        assert first.error.code == "outcome_unknown"
        second = await kit.call("apply_project_template", **case.arguments)
        assert not second.ok and second.error is not None
        assert second.error.code == "outcome_unknown"
        assert sum(request["method"] == "POST" for request in kit.fake.requests) == 1
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_template_requires_confirmed_ticket_count(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        kit.fake.seed_project_template(402, tickets=[])
        result = await kit.call(
            "apply_project_template",
            project_id=project["project_id"],
            template_id=402,
            operation_id="empty-template-count",
        )
        assert result.ok
        assert result.verification.value == "pending"
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_client_and_project_lists_scope_from_itflow_and_omit_long_text(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": None, "ticket_ids": None},
    ) as kit:
        kit.fake.seed_client(17, name="Visible Client")
        kit.fake.seed_client(18, name="Hidden Client")
        kit.fake.seed_project(
            project_client_id=17,
            project_name="Visible Project",
            project_description="private long text",
        )
        clients = await kit.call("list_clients", search="visible")
        projects = await kit.call("list_projects", status="open", search="visible")
        assert clients.ok and clients.data == {
            "items": [
                {
                    "client_id": 17,
                    "client_name": "Visible Client",
                    "client_abbreviation": None,
                    "client_type": None,
                    "client_lead": None,
                    "client_created_at": None,
                    "client_updated_at": None,
                    "client_archived_at": None,
                }
            ]
        }
        assert projects.ok and projects.data is not None
        item = projects.data["items"][0]
        assert item["project_client_id"] == 17
        assert "project_description" not in item
