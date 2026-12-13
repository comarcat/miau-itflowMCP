from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import pytest
from tests.toolkit import HiddenState, MutationCase, ReadCase, Refusal, ToolKit
from tests.toolkit.checks import (
    definitive_rejection,
    forbidden_roles,
    payload_mismatch,
    read_only,
    run_mutation_suite,
    run_read_suite,
)

from miautrix_itflow_mcp.entities import Client, Project, ProjectStats, Ticket
from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Role


@pytest.mark.anyio
async def test_A02_internal_project_creation_is_scoped_and_verified(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [0]},
        allowed_client_ids=[0],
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
async def test_create_retry_does_not_adopt_a_predictable_planted_reference(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [0]},
        allowed_client_ids=[0],
    ) as kit:
        identity = kit.app.identities.current()
        operation_id = "forged-ref-attack-001"
        old_digest = hashlib.sha256(f"{identity.name}\0{operation_id}".encode()).hexdigest()[:16]
        old_ref = f"MCP-REF:{old_digest}"
        kit.fake.seed_project(
            project_id=901,
            project_client_id=0,
            project_name="Attacker planted record",
            project_description=old_ref,
        )
        kit.fake.inject_fault("projects/create.php", "drop", after=False)
        arguments = {
            "project_name": "Victim project",
            "client_id": 0,
            "operation_id": operation_id,
            "description": "Victim description",
        }
        first = await kit.call("create_project", **arguments)
        assert not first.ok and first.error is not None
        assert first.error.code == "upstream_rejected"
        # Model a crash after the attempt marker but before the POST reaches ITFlow.
        await kit.operation_runner.database.set_status(identity.name, operation_id, "unknown")
        await kit.operation_runner.database.set_step(
            identity.name, operation_id, "create_project", "unknown"
        )
        retry = await kit.call("create_project", **arguments)
        assert not retry.ok and retry.error is not None
        assert retry.error.code == "outcome_unknown"
        assert retry.entity_id != 901
        assert sum(row["method"] == "POST" for row in kit.fake.requests) == 1


@pytest.mark.anyio
async def test_create_project_strips_caller_references_from_name_and_description(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [0]},
        allowed_client_ids=[0],
    ) as kit:
        result = await kit.call(
            "create_project",
            project_name="Project MCP-REF:caller-value",
            client_id=0,
            description="Description mCp-ReF:attacker-value",
            operation_id="project-ref-strip-001",
        )
        assert result.ok and result.data
        assert result.data["project_name"] == "Project"
        assert "caller-value" not in result.data["project_name"]
        description = result.data["project_description"]
        assert "attacker-value" not in description
        assert len(re.findall(r"MCP-REF:[0-9a-f]{16}", description, re.IGNORECASE)) == 1


@pytest.mark.anyio
async def test_A04_update_verifies_fields_and_replay_does_not_post_twice(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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
async def test_A09_project_status_uses_compact_authoritative_stats_and_separate_ticket_list(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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
        assert "tickets" not in project_result.data
        assert project_result.data["stats"]["tickets"] == 1
        assert status.ok and status.data is not None
        assert status.data["tickets"] == {
            "total": 1,
            "done": 0,
            "open": 1,
            "overdue": 0,
            "percent_done": 0.0,
        }
        assert status.data["tasks"] == {"total": 0, "done": 0}
        assert status.data["hours"] == {"worked": 0.0, "budget": 12.5}
        assert status.data["dates"] == {"start": "2026-01-01", "due": "2026-12-01"}
        assert tickets.ok and tickets.data is not None
        assert tickets.data["items"][0]["ticket_id"] > 0
        assert "ticket_details" not in tickets.data["items"][0]


@pytest.mark.anyio
async def test_project_status_filters_and_search_only_narrow_results(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        project = kit.fake.seed_project(project_client_id=17, project_contact_id=0)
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
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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


@pytest.mark.anyio
async def test_unknown_project_contact_is_treated_as_having_a_contact(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_id=1, project_client_id=17)
        assert "project_contact_id" not in project
        result = await kit.call(
            "apply_project_template",
            project_id=project["project_id"],
            template_id=101,
            operation_id="template-contact-unknown-001",
        )
        assert not result.ok and result.error is not None
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(request["method"] == "POST" for request in kit.fake.requests)


def _create_case(kit: ToolKit) -> MutationCase:
    def seed(fake):
        fake.seed_client(17, name="Client 17")
        fake.seed_client(18, name="Hidden Client")

    return MutationCase(
        tool="create_project",
        arguments={
            "project_name": "Mutation Project",
            "client_id": 17,
            "operation_id": "project-create-case-001",
            "description": "A project description",
            "start": "2026-01-01",
            "due": "2026-02-01",
            "budget_hours": 12.5,
        },
        posts=1,
        seed=seed,
        effect=lambda fake, _seed: sum(
            row.get("project_name") == "Mutation Project" for row in fake.rows["projects"]
        ),
        step_endpoints=("projects/create.php",),
        scope_checks=(("client_id", 999, 18),),
        refusals=(
            Refusal(
                "invalid_name", ErrorCode.INVALID_INPUT, {"project_name": "bad\nname"}, requests=0
            ),
            Refusal("invalid_date", ErrorCode.INVALID_INPUT, {"start": "2026-02-30"}, requests=0),
            Refusal(
                "due_before_start",
                ErrorCode.INVALID_INPUT,
                {"start": "2026-03-01", "due": "2026-02-01"},
                requests=0,
            ),
            Refusal(
                "budget_precision", ErrorCode.INVALID_INPUT, {"budget_hours": 12.345}, requests=0
            ),
            Refusal(
                "budget_limit", ErrorCode.INVALID_INPUT, {"budget_hours": 1000000.0}, requests=0
            ),
        ),
        body_keys=(
            frozenset(
                {
                    "project_name",
                    "client_id",
                    "project_description",
                    "project_start",
                    "project_due",
                    "project_budget_hours",
                }
            ),
        ),
        client_id=17,
        ref_steps=(0,),
        mismatch_arguments={"project_name": "Changed payload"},
        declared_fields=set(Project.model_fields) - {"tickets", "stats"},
        embedded_seed=lambda fake, _seed: fake.seed_ticket(
            ticket_id=9007,
            ticket_number=9008,
            ticket_client_id=18,
            ticket_project_id=1,
            ticket_subject="HIDDEN-OTHER-CLIENT-TICKET-9007",
        ),
        embedded_scopes={"client_ids": [17], "project_ids": [1]},
        embedded_hidden_strings=("HIDDEN-OTHER-CLIENT-TICKET-9007",),
        embedded_hidden_numbers=(9007, 9008),
        not_applicable={
            "hidden_states": "client existence has no state-based creation refusal",
            "satisfied_arguments": "create_project intentionally creates a new entity each time",
            "coerced_arguments": "values that ITFlow would alter are rejected before POST",
        },
        kit=kit,
    )


def _update_case(kit: ToolKit) -> MutationCase:
    def seed(fake):
        fake.seed_client(17, name="Client 17")
        fake.seed_client(18, name="Hidden Client")
        fake.seed_project(
            project_client_id=17,
            project_id=1,
            project_name="Before",
            project_updated_at="2026-12-10 00:00:00",
        )
        fake.seed_project(project_client_id=18, project_id=18, project_name="Hidden")

    return MutationCase(
        tool="update_project",
        arguments={
            "project_id": 1,
            "operation_id": "project-update-case-001",
            "project_name": "Mutation Updated",
            "description": "Updated project description",
        },
        posts=1,
        seed=seed,
        effect=lambda fake, _seed: sum(
            row.get("project_name") == "Mutation Updated" for row in fake.rows["projects"]
        ),
        step_endpoints=("projects/update.php",),
        scope_checks=(("project_id", 99999, 18),),
        hidden_states=(
            HiddenState(
                "completed",
                lambda fake, _seed: fake.rows["projects"][-1].update(
                    project_completed_at="2026-12-01 00:00:00"
                ),
            ),
            HiddenState(
                "archived",
                lambda fake, _seed: fake.rows["projects"][-1].update(
                    project_archived_at="2026-12-01 00:00:00"
                ),
            ),
            HiddenState("stale", arguments={"expected_updated_at": "1999-01-01 00:00:00"}),
        ),
        refusals=(
            Refusal(
                "stale",
                ErrorCode.CONFLICT,
                {"expected_updated_at": "1999-01-01 00:00:00"},
            ),
            Refusal(
                "completed",
                ErrorCode.PRECONDITION_FAILED,
                {},
                seed=lambda fake, _seed: fake.rows["projects"][0].update(
                    project_completed_at="2026-12-01 00:00:00"
                ),
            ),
            Refusal(
                "archived",
                ErrorCode.PRECONDITION_FAILED,
                {},
                seed=lambda fake, _seed: fake.rows["projects"][0].update(
                    project_archived_at="2026-12-01 00:00:00"
                ),
            ),
            Refusal(
                "no_fields",
                ErrorCode.INVALID_INPUT,
                {"project_name": None, "description": None, "expected_updated_at": None},
                requests=0,
            ),
            Refusal(
                "only_expected_updated_at",
                ErrorCode.INVALID_INPUT,
                {
                    "project_name": None,
                    "description": None,
                    "expected_updated_at": "2026-12-10 00:00:00",
                },
                requests=0,
            ),
            Refusal(
                "budget_conflict",
                ErrorCode.INVALID_INPUT,
                {"budget_hours": 8.0, "clear_budget": True},
                requests=0,
            ),
            Refusal(
                "invalid_due_order",
                ErrorCode.INVALID_INPUT,
                {"start": "2026-03-01", "due": "2026-02-01"},
                requests=0,
            ),
            Refusal(
                "invalid_budget_precision",
                ErrorCode.INVALID_INPUT,
                {"budget_hours": 8.123},
                requests=0,
            ),
            Refusal(
                "invalid_description_tag",
                ErrorCode.INVALID_INPUT,
                {"description": "unsafe<value"},
                requests=0,
            ),
        ),
        body_keys=(frozenset({"project_id", "client_id", "project_name", "project_description"}),),
        client_id=17,
        satisfied_arguments={"description": None, "expected_updated_at": None},
        unsatisfied_arguments={
            "project_name": "Mutation Updated Again",
            "description": None,
            "expected_updated_at": None,
        },
        unsatisfied_body_keys=frozenset({"project_id", "client_id", "project_name"}),
        mismatch_arguments={"project_name": "Different update"},
        declared_fields=set(Project.model_fields) - {"tickets", "stats"},
        is_update=True,
        ref_steps=(0,),
        foreign_arguments={"description": "A distinct operation B description"},
        updated_row=lambda fake, _seed: fake.rows["projects"][0],
        embedded_seed=lambda fake, _seed: fake.seed_ticket(
            ticket_id=9007,
            ticket_number=9008,
            ticket_client_id=18,
            ticket_project_id=1,
            ticket_subject="HIDDEN-OTHER-CLIENT-TICKET-9007",
        ),
        embedded_scopes={"client_ids": [17], "project_ids": [1]},
        embedded_hidden_strings=("HIDDEN-OTHER-CLIENT-TICKET-9007",),
        embedded_hidden_numbers=(9007, 9008),
        not_applicable={
            "coerced_arguments": "values that ITFlow would alter are rejected before POST",
        },
        kit=kit,
    )


def _template_case(kit: ToolKit) -> MutationCase:
    def seed(fake):
        fake.seed_client(17, name="Client 17")
        fake.seed_client(18, name="Hidden Client")
        fake.seed_project(
            project_client_id=17, project_id=1, project_contact_id=0, project_name="Project Alpha"
        )
        fake.seed_project(
            project_client_id=18, project_id=18, project_contact_id=0, project_name="Project Hidden"
        )
        fake.seed_project_template(101, ticket_count=1)

    return MutationCase(
        tool="apply_project_template",
        arguments={
            "project_id": 1,
            "template_id": 101,
            "operation_id": "project-template-case-001",
            "allow_existing_tickets": True,
        },
        posts=1,
        seed=seed,
        effect=lambda fake, _seed: sum(
            row.get("ticket_project_id") == 1 and row.get("ticket_client_id") == 17
            for row in fake.rows["tickets"]
        ),
        step_endpoints=("projects/apply_template.php",),
        reconciliation_supported=False,
        scope_checks=(("project_id", 99999, 18),),
        hidden_states=(
            HiddenState(
                "completed",
                lambda fake, _seed: fake.rows["projects"][-1].update(
                    project_completed_at="2026-12-01 00:00:00"
                ),
            ),
            HiddenState(
                "archived",
                lambda fake, _seed: fake.rows["projects"][-1].update(
                    project_archived_at="2026-12-01 00:00:00"
                ),
            ),
            HiddenState(
                "contact",
                lambda fake, _seed: fake.rows["projects"][-1].update(project_contact_id=5),
            ),
        ),
        refusals=(
            Refusal(
                "completed",
                ErrorCode.PRECONDITION_FAILED,
                {},
                seed=lambda fake, _seed: fake.rows["projects"][0].update(
                    project_completed_at="2026-12-01 00:00:00"
                ),
            ),
            Refusal(
                "archived",
                ErrorCode.PRECONDITION_FAILED,
                {},
                seed=lambda fake, _seed: fake.rows["projects"][0].update(
                    project_archived_at="2026-12-01 00:00:00"
                ),
            ),
            Refusal(
                "contact",
                ErrorCode.PRECONDITION_FAILED,
                {},
                seed=lambda fake, _seed: fake.rows["projects"][0].update(project_contact_id=5),
            ),
            Refusal(
                "existing_tickets",
                ErrorCode.CONFLICT,
                {"allow_existing_tickets": False},
                seed=lambda fake, _seed: fake.seed_ticket(ticket_client_id=17, ticket_project_id=1),
            ),
        ),
        body_keys=(frozenset({"project_id", "client_id", "project_template_id"}),),
        client_id=17,
        mismatch_arguments={"template_id": 102},
        declared_fields=(set(Project.model_fields) - {"tickets", "stats"}) | {"tickets_raised"},
        embedded_seed=lambda fake, _seed: fake.seed_ticket(
            ticket_id=9007,
            ticket_number=9008,
            ticket_client_id=18,
            ticket_project_id=1,
            ticket_subject="HIDDEN-OTHER-CLIENT-TICKET-9007",
        ),
        embedded_scopes={"client_ids": [17], "project_ids": [1]},
        embedded_hidden_strings=("HIDDEN-OTHER-CLIENT-TICKET-9007",),
        embedded_hidden_numbers=(9007, 9008),
        not_applicable={
            "ref_steps": (
                "apply_template has no reference field; uncertain outcomes require human review"
            ),
            "satisfied_arguments": "applying a template again raises another set of tickets",
            "coerced_arguments": "template and project IDs are used without coercion",
        },
        kit=kit,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("case_factory", [_create_case, _update_case, _template_case])
async def test_project_mutation_shared_guarantees(tmp_path: Path, case_factory: Any) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        case = case_factory(kit)
        await run_mutation_suite(case, kit)


@pytest.mark.anyio
async def test_project_creation_role_readonly_and_rejection_guards(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        case = _create_case(kit)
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
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        await payload_mismatch(kit, _create_case(kit), {"project_name": "Changed payload"})
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_update_connect_failure_is_retryable_and_posts_once_per_attempt(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        case = _update_case(kit)
        from tests.toolkit.checks import uncertain_retry

        await uncertain_retry(kit, case, "projects/update.php", after=False)
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_update_without_description_preserves_lines_and_write_result_is_project_only(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        original = "First line\nSecond line MCP-REF:aaaaaaaaaaaaaaaa"
        project = kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Before",
            project_description=original,
            project_contact_id=0,
        )
        kit.fake.seed_ticket(ticket_id=701, ticket_client_id=17, ticket_project_id=1)
        result = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-name-preserve-description-001",
            project_name="After",
        )
        assert result.ok and result.data is not None
        assert "tickets" not in result.data and "stats" not in result.data
        assert project["project_description"] == original
        post = next(row for row in kit.fake.requests if row["method"] == "POST")
        assert "project_description" not in post["body"]
        assert kit.fake.rows["projects"][0]["project_description"] == original
        already_satisfied = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-name-already-satisfied-001",
            project_name="After",
        )
        assert already_satisfied.ok and already_satisfied.data is not None
        assert "tickets" not in already_satisfied.data and "stats" not in already_satisfied.data


@pytest.mark.anyio
async def test_update_keeps_each_stored_ref_and_removes_caller_ref_case_insensitively(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Before",
            project_description="Existing description MCP-REF:aaaaaaaaaaaaaaaa",
            project_contact_id=0,
        )
        result = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-ref-retention-001",
            description="New first line\nNew second line mCp-ReF:bbbbbbbbbbbbbbbb",
        )
        assert result.ok and result.data is not None
        description = result.data["project_description"]
        refs = re.findall(r"MCP-REF:[0-9a-f]{16}", description, re.IGNORECASE)
        assert len(refs) == 2
        assert sum(ref.casefold() == "mcp-ref:aaaaaaaaaaaaaaaa" for ref in refs) == 1
        assert "bbbbbbbbbbbbbbbb" not in description
        assert "New first line\nNew second line" in description
        assert "tickets" not in result.data and "stats" not in result.data


@pytest.mark.anyio
async def test_same_description_with_new_operation_ids_is_already_satisfied(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Project",
            project_description="Original description",
        )
        results = [
            await kit.call(
                "update_project",
                project_id=1,
                operation_id=f"repeat-description-{index}",
                description="New description",
            )
            for index in range(1, 4)
        ]
        assert all(result.ok for result in results)
        assert results[0].verification.value == "verified"
        assert results[1].verification.value == "not_applicable"
        assert results[2].verification.value == "not_applicable"
        assert sum(row["method"] == "POST" for row in kit.fake.requests) == 1
        stored = kit.fake.rows["projects"][0]["project_description"]
        refs = re.findall(r"MCP-REF:[0-9a-f]{16}", stored, re.IGNORECASE)
        assert len(refs) == 1


@pytest.mark.anyio
async def test_duplicate_stored_reference_is_kept_once_across_description_changes(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        old_ref = "MCP-REF:aaaaaaaaaaaaaaaa"
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Project",
            project_description=f"Original {old_ref} {old_ref}",
        )
        for op_id, description in (
            ("change-description-one", "Changed once"),
            ("change-description-two", "Changed twice"),
        ):
            result = await kit.call(
                "update_project",
                project_id=1,
                operation_id=op_id,
                description=description,
            )
            assert result.ok and result.data is not None
        stored = kit.fake.rows["projects"][0]["project_description"]
        refs = re.findall(r"MCP-REF:[0-9a-f]{16}", stored, re.IGNORECASE)
        assert sum(ref.casefold() == old_ref.casefold() for ref in refs) == 1
        assert len({ref.casefold() for ref in refs}) == 3


@pytest.mark.anyio
async def test_update_lost_answer_retries_same_operation_without_second_post(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Before",
            project_updated_at="2026-12-10 00:00:00",
        )
        arguments = {
            "project_id": 1,
            "operation_id": "update-lost-answer-001",
            "project_name": "After",
            "expected_updated_at": "2026-12-10 00:00:00",
        }
        kit.fake.inject_fault("projects/update.php", "drop", after=True)
        first = await kit.call("update_project", **arguments)
        assert not first.ok and first.error is not None
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        second = await kit.call("update_project", **arguments)
        assert second.ok and second.data is not None
        assert "tickets" not in second.data and "stats" not in second.data
        assert sum(row["method"] == "POST" for row in kit.fake.requests) == 1


@pytest.mark.anyio
async def test_update_without_description_reconcile_uses_target_fields(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Before",
            project_due="2026-03-01",
        )
        arguments = {
            "project_id": 1,
            "operation_id": "update-target-reconcile-001",
            "project_name": "After",
            "due": "2026-04-01",
        }
        kit.fake.inject_fault("projects/update.php", "drop", after=True)
        first = await kit.call("update_project", **arguments)
        assert not first.ok and first.error is not None
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        # Simulate an intervening writer changing a target field after our reply was lost.
        kit.fake.rows["projects"][0]["project_due"] = "2026-03-15"
        second = await kit.call("update_project", **arguments)
        assert not second.ok and second.error is not None
        assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert sum(row["method"] == "POST" for row in kit.fake.requests) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("project_dates", "arguments"),
    [
        ({"project_start": "2026-03-15", "project_due": "2026-04-15"}, {"due": "2026-03-14"}),
        ({"project_start": "2026-03-15", "project_due": "2026-04-15"}, {"start": "2026-04-16"}),
    ],
)
async def test_update_checks_order_against_stored_date_when_only_one_is_supplied(
    tmp_path: Path, project_dates: dict[str, str], arguments: dict[str, str]
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(project_id=1, project_client_id=17, **project_dates)
        result = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-stored-date-order-001",
            **arguments,
        )
        assert not result.ok and result.error is not None
        assert result.error.code is ErrorCode.INVALID_INPUT
        assert not any(row["method"] == "POST" for row in kit.fake.requests)


@pytest.mark.anyio
async def test_project_mutation_annotations_remain_destructive(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR) as kit:
        assert kit._client is not None
        listed = await kit._client.list_tools()
        tools = {tool.name: tool for tool in listed.tools}
        assert tools["update_project"].annotations is not None
        assert tools["apply_project_template"].annotations is not None
        assert tools["update_project"].annotations.destructive_hint is True
        assert tools["apply_project_template"].annotations.destructive_hint is True


@pytest.mark.anyio
async def test_apply_template_description_warns_about_uncertain_ticket_count(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR) as kit:
        assert kit._client is not None
        listed = await kit._client.list_tools()
        tool = next(item for item in listed.tools if item.name == "apply_project_template")
        assert tool.description is not None
        assert "compare the project's ticket count in ITFlow first" in tool.description
        assert "Do not repeat it with allow_existing_tickets" in tool.description


@pytest.mark.anyio
async def test_expected_updated_at_match_passes_and_stale_timestamp_refuses(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        kit.fake.seed_client(17, name="Client 17")
        kit.fake.seed_project(
            project_id=1,
            project_client_id=17,
            project_name="Before",
            project_updated_at="2026-12-09 00:00:00",
        )
        matching = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-expected-match-001",
            project_name="After",
            expected_updated_at="2026-12-09 00:00:00",
        )
        assert matching.ok
        before_posts = sum(row["method"] == "POST" for row in kit.fake.requests)
        stale = await kit.call(
            "update_project",
            project_id=1,
            operation_id="update-expected-stale-001",
            project_name="Changed again",
            expected_updated_at="2026-12-09 00:00:00",
        )
        assert not stale.ok and stale.error is not None
        assert stale.error.code is ErrorCode.CONFLICT
        assert sum(row["method"] == "POST" for row in kit.fake.requests) == before_posts


@pytest.mark.anyio
async def test_project_template_uncertain_response_requires_human_review(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        case = _template_case(kit)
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
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17, project_contact_id=0)
        kit.fake.seed_project_template(402, tickets=[])
        result = await kit.call(
            "apply_project_template",
            project_id=project["project_id"],
            template_id=402,
            operation_id="empty-template-count",
        )
        assert result.ok
        assert result.verification.value == "verified"
        assert result.data is not None and result.data["tickets_raised"] == 0
        kit.fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_client_and_project_lists_scope_from_itflow_and_omit_long_text(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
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


def _list_clients_case(kit: ToolKit) -> ReadCase:
    return ReadCase(
        tool="list_clients",
        arguments={},
        seed_visible=lambda fake: fake.seed_client(17, name="Visible Client"),
        seed_hidden=lambda fake: fake.seed_client(18, name="Hidden Client Marker"),
        visible_effect=lambda _fake, row: row["client_id"] == 17,
        declared_fields=set(Client.model_fields),
        not_applicable={
            "missing_arguments": "list_clients is a listing",
            "embedded_seed": "client records do not embed other entities",
        },
        kit=kit,
    )


def _list_projects_case(kit: ToolKit) -> ReadCase:
    return ReadCase(
        tool="list_projects",
        arguments={"status": "all"},
        seed_visible=lambda fake: fake.seed_project(
            project_id=71, project_client_id=17, project_name="Visible Project"
        ),
        seed_hidden=lambda fake: fake.seed_project(
            project_id=90, project_client_id=18, project_name="Hidden Project Marker"
        ),
        visible_effect=lambda _fake, row: row["project_id"] == 71,
        declared_fields=set(Project.model_fields) | set(ProjectStats.model_fields),
        not_applicable={
            "missing_arguments": "list_projects is a listing",
            "embedded_seed": "a project listing does not embed child entities",
        },
        kit=kit,
    )


def _project_read_case(kit: ToolKit, tool: str) -> ReadCase:
    def visible(fake):
        project = fake.seed_project(
            project_id=71, project_client_id=17, project_name="Visible Project"
        )
        fake.seed_ticket(
            ticket_id=1,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Visible Project Ticket",
            ticket_status=2,
        )
        fake.seed_task(task_id=1, task_ticket_id=1, ticket_client_id=17, task_name="Visible task")
        return project

    def hidden(fake):
        return fake.seed_project(
            project_id=90, project_client_id=18, project_name="Hidden Project Marker"
        )

    def embedded(fake):
        fake.seed_project(
            project_id=80,
            project_client_id=0,
            project_name="Internal operations",
        )
        fake.seed_ticket(
            ticket_id=11,
            ticket_client_id=0,
            ticket_project_id=80,
            ticket_subject="Internal work",
            ticket_status=2,
        )
        fake.seed_ticket(
            ticket_id=905,
            ticket_client_id=17,
            ticket_project_id=80,
            ticket_subject="Foreign Firewall Secret",
            ticket_status=2,
        )
        fake.seed_ticket(
            ticket_id=906,
            ticket_client_id=18,
            ticket_project_id=80,
            ticket_subject="Foreign VPN Secret",
            ticket_status=2,
        )

    if tool == "get_project_status":
        declared = {
            "project_id",
            "project_name",
            "project_client_id",
            "dates",
            "start",
            "due",
            "tickets",
            "tasks",
            "hours",
            "total",
            "done",
            "open",
            "overdue",
            "percent_done",
            "worked",
            "budget",
            "last_activity",
        }
    else:
        declared = set(Project.model_fields) | set(ProjectStats.model_fields)
    return ReadCase(
        tool=tool,
        arguments={"project_id": 71},
        seed_visible=visible,
        seed_hidden=hidden,
        visible_effect=lambda _fake, row: row["project_id"] == 71,
        declared_fields=declared,
        hidden_arguments={"project_id": 90},
        missing_arguments={"project_id": 99999},
        embedded_seed=embedded,
        embedded_arguments={"project_id": 80},
        embedded_scopes={"client_ids": [0], "project_ids": [80]},
        embedded_hidden_strings=("Foreign Firewall Secret", "Foreign VPN Secret"),
        embedded_hidden_numbers=(905, 906, 3),
        kit=kit,
    )


def _list_project_tickets_case(kit: ToolKit) -> ReadCase:
    def seed_container(fake):
        fake.seed_project(project_id=71, project_client_id=0, project_name="Internal project")
        fake.seed_ticket(
            ticket_id=11,
            ticket_client_id=0,
            ticket_project_id=71,
            ticket_subject="Visible internal ticket",
            ticket_status=2,
        )
        fake.seed_ticket(
            ticket_id=905,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Foreign firewall marker",
            ticket_status=2,
        )

    def add_hidden(fake):
        return fake.seed_ticket(
            ticket_id=906,
            ticket_client_id=18,
            ticket_project_id=71,
            ticket_subject="Foreign VPN marker",
            ticket_status=2,
        )

    return ReadCase(
        tool="list_project_tickets",
        arguments={"project_id": 71},
        seed_visible=seed_container,
        seed_hidden=add_hidden,
        visible_effect=lambda _fake, _row: any(
            row.get("ticket_id") == 11 for row in _fake.rows["tickets"]
        ),
        declared_fields=set(Ticket.model_fields),
        not_applicable={"missing_arguments": "list_project_tickets is a listing"},
        embedded_seed=seed_container,
        embedded_arguments={"project_id": 71},
        embedded_scopes={"client_ids": [0], "project_ids": [71]},
        embedded_hidden_strings=("Foreign firewall marker", "Foreign VPN marker"),
        embedded_hidden_numbers=(905, 906, 3),
        kit=kit,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("case_factory", "scopes"),
    [
        (_list_clients_case, {"client_ids": [17]}),
        (_list_projects_case, {"client_ids": [17]}),
        (
            lambda kit: _project_read_case(kit, "get_project"),
            {"client_ids": [17]},
        ),
        (
            lambda kit: _project_read_case(kit, "get_project_status"),
            {"client_ids": [17]},
        ),
        (
            _list_project_tickets_case,
            {"client_ids": [0], "project_ids": [71]},
        ),
    ],
)
async def test_project_read_shared_guarantees(
    tmp_path: Path, case_factory: Any, scopes: dict[str, Any]
) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes=scopes) as kit:
        await run_read_suite(case_factory(kit), kit)


@pytest.mark.anyio
async def test_A09_get_project_exposes_phases_but_a_listing_and_a_write_do_not(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17, project_name="Phased")
        kit.fake.seed(
            "project_phases",
            project_phase_id=4,
            project_phase_project_id=project["project_id"],
            project_phase_name="Definition",
            project_phase_order=1,
        )
        kit.fake.seed_ticket(
            ticket_client_id=17,
            ticket_project_id=project["project_id"],
            ticket_project_phase_id=4,
        )

        read = await kit.call("get_project", project_id=project["project_id"])
        listing = await kit.call("list_projects")
        tickets = await kit.call("list_project_tickets", project_id=project["project_id"])

        assert read.ok and read.data is not None
        assert [phase["project_phase_id"] for phase in read.data["phases"]] == [4]
        assert read.data["phases"][0]["project_phase_name"] == "Definition"
        assert read.data["phases"][0]["stats"]["tickets"] == 1
        assert listing.ok and listing.data is not None
        assert all("phases" not in item for item in listing.data["items"])
        assert tickets.ok and tickets.data is not None
        assert tickets.data["items"][0]["ticket_project_phase_id"] == 4
