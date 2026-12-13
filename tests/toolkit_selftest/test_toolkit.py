"""Self-test of the shared kit: correct sample tools pass every check, and each broken
variant of them fails the named check for the stated reason."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import MutationCase, ReadCase, ToolKit
from tests.toolkit.checks import (
    error_text_safe,
    mutation_checks,
    plant_markers,
    read_output_safe,
    run_mutation_suite,
    run_read_suite,
)
from tests.toolkit_selftest.samples import CASES, install, register_samples, seed_world

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import MUTATIONS, Role, ToolName
from miautrix_itflow_mcp.tools import register_tool

READS = {"get_ticket", "list_project_tickets", "get_project"}


@dataclass(frozen=True)
class Variant:
    defect: str
    tool: str
    check: str
    reason: str  # regular expression the failure message must match


VARIANTS = (
    Variant("post_outside_runner", "add_internal_note", "forbidden_roles", r"role reader.*got ok"),
    Variant("post_in_prepare", "add_internal_note", "request_bodies", r"expected POSTs to"),
    Variant("post_twice", "add_internal_note", "request_bodies", r"expected POSTs to"),
    Variant(
        "scope_from_args",
        "add_internal_note",
        "scope",
        r"scope-not-found\] out of scope entity must give not_found \(with",
    ),
    Variant(
        "read_scope_from_args",
        "get_ticket",
        "read_hidden_equals_missing",
        r"hidden entity must give not_found",
    ),
    Variant("list_wrong_scope", "list_project_tickets", "read_scope", r"hidden row changed"),
    Variant("list_count_leak", "list_project_tickets", "read_scope", r"hidden row changed"),
    Variant(
        "read_undeclared_field", "get_ticket", "read_scope", r"undeclared field.*ticket_prefix"
    ),
    Variant("read_url_key", "get_ticket", "read_scope", r"privacy\] 'ticket_url"),
    Variant("reconcile_none", "add_internal_note", "lost_after", r"must reconcile"),
    Variant("reconcile_wrong_row", "add_internal_note", "reconcile_foreign", r"found A's entity"),
    Variant("reconcile_always_ok", "add_internal_note", "lost_before", r"outcome_unknown on every"),
    Variant("verify_no_compare", "add_internal_note", "verify_noop", r"stored nothing"),
    Variant(
        "verify_skips_type", "add_internal_note", "verify_fields", r"different ticket_reply_type"
    ),
    Variant("verify_ignores_assignee", "update_work_package", "coercion", r"another value"),
    Variant("precheck_in_prepare", "create_task", "lost_after", r"code=outcome_unknown"),
    Variant("stale_check_in_prepare", "update_work_package", "lost_after", r"code=outcome_unknown"),
    Variant("no_precheck", "create_task", "refusal:duplicate", r"expected conflict, got ok=True"),
    Variant("ref_missing", "add_internal_note", "lost_after", r"must reconcile"),
    Variant("already_satisfied_wrong", "update_work_package", "update_diff", r"already satisfied"),
    Variant("public_reply", "add_internal_note", "customer_contact", r"must be Internal"),
    Variant("ticket_notify", "add_internal_note", "request_bodies", r"ticket_notify"),
    Variant("second_step_after_uncertain", "complete_task", "lost_before", r"nothing may run"),
    Variant(
        "error_upstream_text", "add_internal_note", "refusal:closed", r"error message contains"
    ),
    Variant("error_arg_value", "add_internal_note", "refusal:closed", r"error message contains"),
    Variant(
        "read_hidden_differs",
        "get_ticket",
        "read_hidden_equals_missing",
        r"hidden entity must give not_found, got ok=False code=forbidden",
    ),
    Variant("mutation_hidden_differs", "add_internal_note", "scope", r"scope-indistinguishable"),
    Variant(
        "refuse_before_authorize",
        "add_internal_note",
        "hidden_state",
        r"hidden entity is 'closed'|\bclosed\b",
    ),
    Variant(
        "stale_before_authorize",
        "update_work_package",
        "expected_hidden",
        r"stale expected_updated_at",
    ),
    Variant(
        "payload_not_hashed",
        "add_internal_note",
        "payload_mismatch",
        r"must give operation_mismatch",
    ),
    Variant("mutation_returns_raw_row", "update_work_package", "output", r"privacy\] 'ticket_url"),
    Variant(
        "update_empty_ok", "update_work_package", "refusal:no_fields", r"expected invalid_input"
    ),
    Variant(
        "update_expected_only_ok",
        "update_work_package",
        "refusal:only_expected_updated_at",
        r"expected invalid_input",
    ),
    Variant(
        "embedded_unfiltered", "get_project", "read_embedded", r"of another client is in the output"
    ),
    Variant("embedded_total_leak", "get_project", "read_embedded", r"number\(s\)"),
    Variant("update_extra_fields", "update_work_package", "request_bodies", r"body keys"),
    Variant("late_validation", "add_internal_note", "refusal:blank_note", r"at most 0 request"),
    Variant(
        "mutation_embedded_leak",
        "update_project",
        "embedded_mutation",
        r"first call: 'Secret customer.*another client",
    ),
    Variant("mutation_total_leak", "update_project", "embedded_mutation", r"first call: number"),
    Variant(
        "satisfied_embedded_leak",
        "update_project",
        "embedded_mutation",
        r"already-satisfied repeat: 'Secret",
    ),
    Variant(
        "expected_ignored",
        "update_work_package",
        "expected_stale",
        r"stale expected_updated_at must give conflict",
    ),
    Variant(
        "expected_wrong_field",
        "update_work_package",
        "expected_right",
        r"real updated_at must be accepted",
    ),
    Variant(
        "stale_check_in_prepare", "update_work_package", "expected_lost", r"code=outcome_unknown"
    ),
    Variant(
        "expected_prepare_only",
        "update_work_package",
        "expected_race",
        r"between prepare and precheck",
    ),
    Variant(
        "update_not_destructive",
        "update_work_package",
        "annotations",
        r"destructiveHint is False, expected True",
    ),
    Variant(
        "create_destructive",
        "create_task",
        "annotations",
        r"destructiveHint is True, expected False",
    ),
)


def _make(tmp_path: Path, defect: str | None = None, **settings: Any) -> ToolKit:
    kit = ToolKit(tmp_path, role=Role.ORCHESTRATOR, discover=False, **settings)
    install(kit, defect)
    return kit


PROJECT_SCOPES = {"scopes": {"client_ids": [0, 17], "project_ids": [80, 90]}}


def _settings(tool: str) -> dict[str, Any]:
    """update_project needs project ids in the orchestrator's scope (ARCHITECTURE.md 6)."""
    return PROJECT_SCOPES if tool == "update_project" else {}


@pytest.mark.anyio
@pytest.mark.parametrize("tool", sorted(CASES))
async def test_correct_sample_passes_the_whole_suite(tool: str, tmp_path: Path) -> None:
    async with _make(tmp_path, **_settings(tool)) as kit:
        case = CASES[tool](kit)
        if tool in READS:
            await run_read_suite(case)
        else:
            await run_mutation_suite(case)


@pytest.mark.anyio
@pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: v.defect)
async def test_broken_variant_fails_the_named_check(variant: Variant, tmp_path: Path) -> None:
    async with _make(tmp_path, variant.defect, **_settings(variant.tool)) as kit:
        case = CASES[variant.tool](kit)
        runner = run_read_suite if variant.tool in READS else run_mutation_suite
        with pytest.raises(AssertionError, match=variant.reason) as failure:
            await runner(case, only=variant.check)
        message = str(failure.value)
        assert message.startswith(variant.check), message
        assert "Traceback" not in message and "internal" not in message.split("]")[0].lower()


def test_every_variant_names_a_real_check_and_defect() -> None:
    source = Path(__file__).with_name("samples.py").read_text(encoding="utf-8")
    assert len({(v.defect, v.check) for v in VARIANTS}) == len(VARIANTS) >= 18
    for variant in VARIANTS:
        assert f'"{variant.defect}"' in source, variant.defect
        family = variant.check.split(":")[0]
        if variant.tool in READS:
            assert family in {
                "read_roles",
                "read_scope",
                "read_hidden_equals_missing",
                "read_embedded",
                "read_annotations",
            }
        else:
            kit_less = CASES[variant.tool](None)  # type: ignore[arg-type]
            names = {name.split(":")[0] for name, _ in mutation_checks(kit_less)}
            assert family in names | {"scope"}, variant.check


@pytest.mark.anyio
async def test_a_duplicated_effect_fails_the_exactly_one_assertion(tmp_path: Path) -> None:
    async with _make(tmp_path, "post_twice") as kit:
        case = CASES["add_internal_note"](kit)
        with pytest.raises(AssertionError, match=r"expected 1 POST"):
            await run_mutation_suite(case, only="replay")


@pytest.mark.anyio
async def test_suite_refuses_a_case_without_step_endpoints(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        case = replace(CASES["add_internal_note"](kit), step_endpoints=())
        with pytest.raises(ValueError, match="step_endpoints"):
            await run_mutation_suite(case)


@pytest.mark.anyio
async def test_roles_scopes_reopen_and_restore(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        ticket = seed_world(kit.fake)
        first = await kit.call("get_ticket", ticket_id=ticket["ticket_id"])
        assert first.ok and first.data and first.data["ticket_subject"] == ticket["ticket_subject"]
        for role in Role:
            async with kit.override(role=role):
                assert (await kit.call("get_ticket", ticket_id=1)).ok
            assert kit.role is Role.ORCHESTRATOR
        await kit.reopen()
        assert await kit.call("get_ticket", ticket_id=1) == first
        async with kit.override(scopes={"client_ids": [18], "project_ids": [72]}):
            denied = await kit.call("get_ticket", ticket_id=1)
            assert denied.error and denied.error.code is ErrorCode.NOT_FOUND
        assert kit.scopes == {}
        with pytest.raises(TypeError):
            async with kit.override(nonsense=1):
                pass


@pytest.mark.anyio
async def test_schema_is_enforced_on_every_call(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        seed_world(kit.fake)
        schema = await kit.published_output_schema("get_ticket")
        assert schema["type"] == "object" and "ok" in schema["properties"]
        assert (await kit.call("get_ticket", ticket_id=-1)).error.code is ErrorCode.INVALID_INPUT  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_allowlists_include_internal_client_zero_and_are_adjustable(tmp_path: Path) -> None:
    async with _make(tmp_path, allowed_client_ids=(0, 17), allowed_project_ids=(71,)) as kit:
        kit.fake.seed_ticket(
            ticket_id=7, ticket_client_id=0, ticket_project_id=71, ticket_subject="Internal work"
        )
        kit.fake.seed_ticket(ticket_id=8, ticket_client_id=0, ticket_project_id=0)
        async with kit.override(
            scopes={"client_ids": [0, 17], "project_ids": [71], "ticket_ids": [7]}
        ):
            assert (await kit.call("get_ticket", ticket_id=7)).ok
            # project restriction: a ticket without a project needs ticket_ids (section 6)
            assert not (await kit.call("get_ticket", ticket_id=8)).ok
        async with kit.override(allowed_client_ids=(17,)):
            denied = await kit.call("get_ticket", ticket_id=7)
            assert denied.error and denied.error.code is ErrorCode.NOT_FOUND


@pytest.mark.anyio
async def test_cross_client_and_cross_project_are_separate_checks(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        seed_world(kit.fake)
        kit.fake.seed_ticket(
            ticket_id=702, ticket_client_id=18, ticket_project_id=72, ticket_subject="Other client"
        )
        async with kit.override(scopes={"client_ids": [17]}):
            cross_client = await kit.call("get_ticket", ticket_id=702)
        async with kit.override(allowed_project_ids=(72,)):
            cross_project = await kit.call("get_ticket", ticket_id=1)
        assert cross_client.error and cross_client.error.code is ErrorCode.NOT_FOUND
        assert cross_project.error and cross_project.error.code is ErrorCode.NOT_FOUND


@pytest.mark.anyio
async def test_project_created_by_the_mcp_is_visible_to_restricted_orchestrators(
    tmp_path: Path,
) -> None:
    def create_project(kit: ToolKit) -> None:
        from pydantic import BaseModel, ConfigDict

        from miautrix_itflow_mcp.models import OperationId, Scope
        from miautrix_itflow_mcp.ports import Plan, Step, VerifiedEntity

        class Args(BaseModel):
            model_config = ConfigDict(extra="forbid")
            name: str
            client_id: int
            operation_id: OperationId

        async def handler(args: Args) -> Any:
            async def prepare(_identity: Any, _ref: str) -> Plan:
                async def verify(written: Any) -> VerifiedEntity:
                    return VerifiedEntity(written.insert_id, {"project_id": written.insert_id})

                async def reconcile() -> None:
                    return None

                body = {"project_name": args.name, "client_id": args.client_id}
                return Plan(
                    "project",
                    Scope(args.client_id),
                    (Step("create", WriteEndpoint.PROJECTS_CREATE, body, verify, reconcile),),
                )

            return await kit.app.runner.mutate(
                ToolName.CREATE_PROJECT,
                args.operation_id,
                args.model_dump(exclude={"operation_id"}),
                prepare,
            )

        register_tool(
            kit.server,
            kit.app,
            ToolName.CREATE_PROJECT,
            Args,
            handler,
            description="Test-only project creation.",
            destructive=False,
        )

    kit = _make(tmp_path)
    kit.register_extra = lambda stack: (register_samples(stack), create_project(stack))
    async with kit:
        kit.fake.seed_client(17, name="Client 17")
        # project_ids = [] is the identity that relies on the MCP-created exception, and it
        # is what claude-pm and claude-orchestrator are configured with. This used to pass
        # [71] and still expect a brand new project to be reachable, which is the hole
        # ERR-058 closed: an explicit list is an allowlist now.
        async with kit.override(
            allowed_project_ids=(71,), scopes={"project_ids": [], "ticket_ids": [1]}
        ):
            created = await kit.call(
                "create_project", name="New project", client_id=17, operation_id="create-project-1"
            )
            assert created.ok and created.entity_id
            project_id = created.entity_id
            kit.fake.seed_ticket(
                ticket_id=55,
                ticket_client_id=17,
                ticket_project_id=project_id,
                ticket_subject="In the new project",
            )
            kit.fake.seed_ticket(
                ticket_id=56, ticket_client_id=17, ticket_project_id=98, ticket_subject="Elsewhere"
            )
            assert (await kit.call("get_ticket", ticket_id=55)).ok
            assert not (await kit.call("get_ticket", ticket_id=56)).ok
        # a restart keeps it, and the helper does the same without a creation
        await kit.reopen()
        kit.mark_project_created(98)


@pytest.mark.anyio
async def test_markers_values_and_keys_are_searched_in_the_whole_output() -> None:
    fake = FakeITFlow()
    fake.seed_client(17, name="Visible", client_notes="x")
    markers = plant_markers(fake)
    assert any(m.startswith("MARKER-CLIENT-NOTES") for m in markers)
    with pytest.raises(AssertionError, match="appears in the output"):
        read_output_safe(
            {"data": {"note": f"see {markers[0]}"}}, declared={"note"}, markers=tuple(markers)
        )
    with pytest.raises(AssertionError, match="undeclared field"):
        read_output_safe({"data": {"other": 1}}, declared={"note"})
    with pytest.raises(AssertionError, match="ticket_url"):
        read_output_safe({"data": {"note": "ticket_url_key"}}, declared={"note"})


@pytest.mark.anyio
async def test_error_text_check_flags_upstream_text_and_arguments(tmp_path: Path) -> None:
    from miautrix_itflow_mcp.errors import AppError
    from miautrix_itflow_mcp.models import ToolResult

    async with _make(tmp_path) as kit:
        seed_world(kit.fake)
        leaked = ToolResult.failure(AppError(ErrorCode.CONFLICT, "Quarterly firewall review is x"))
        with pytest.raises(AssertionError, match="error message contains"):
            error_text_safe(leaked, kit, {})
        echoed = ToolResult.failure(AppError(ErrorCode.CONFLICT, "bad value zebra-stripes"))
        with pytest.raises(AssertionError, match="error message contains"):
            error_text_safe(echoed, kit, {"name": "zebra-stripes"})
        error_text_safe(
            ToolResult.failure(AppError(ErrorCode.CONFLICT, "Already exists.")), kit, {}
        )


@pytest.mark.anyio
async def test_loopback_transport_runs_the_same_samples(tmp_path: Path) -> None:
    async with _make(tmp_path, loopback=True) as kit:
        seed_world(kit.fake)
        assert (await kit.call("get_ticket", ticket_id=1)).ok


def test_case_fields_are_documented() -> None:
    readme = (Path(__file__).parents[1] / "toolkit" / "README.md").read_text(encoding="utf-8")
    for name in MutationCase.__dataclass_fields__:
        if name not in {"definitive_arguments", "kit"}:
            assert name in readme or name in {"operation_id"}, name
    for name in ReadCase.__dataclass_fields__:
        assert name in readme or name == "kit", name


@pytest.mark.anyio
async def test_warnings_are_checked_for_upstream_text_and_arguments(tmp_path: Path) -> None:
    from miautrix_itflow_mcp.models import ToolResult

    async with _make(tmp_path) as kit:
        seed_world(kit.fake)
        leaked = ToolResult(ok=True, warnings=("Quarterly firewall review differs.",))
        with pytest.raises(AssertionError, match="error message contains"):
            error_text_safe(leaked, kit, {})
        error_text_safe(
            ToolResult(ok=True, warnings=("assigned_to: stored differently.",)), kit, {}
        )
        read_output_safe(leaked.model_dump(mode="json"), declared={"x"})


def _budget_tools(kit: ToolKit, compare: bool) -> None:
    from pydantic import BaseModel, ConfigDict

    from miautrix_itflow_mcp.entities import Project
    from miautrix_itflow_mcp.errors import AppError
    from miautrix_itflow_mcp.models import OperationId, ToolResult
    from miautrix_itflow_mcp.ports import Plan, Step, VerifiedEntity

    class Args(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        project_id: int
        budget_hours: float
        operation_id: OperationId

    async def handler(args: Args) -> ToolResult:
        async def read() -> Project:
            rows = await kit.app.api.read(ReadEndpoint.PROJECTS, {"project_id": args.project_id})
            return Project.from_api(rows[0])

        async def prepare(identity: Any, _ref: str) -> Plan:
            project = await read()
            kit.app.policy.authorize_scope(identity, ToolName.UPDATE_PROJECT, project.scope())

            async def verify(_written: Any) -> VerifiedEntity:
                current = await read()
                if compare and current.project_budget_hours != args.budget_hours:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored value differs.")
                return VerifiedEntity(current.project_id, {"project_id": current.project_id})

            async def reconcile() -> VerifiedEntity | None:
                current = await read()
                if current.project_budget_hours == args.budget_hours:
                    return VerifiedEntity(current.project_id, {"project_id": current.project_id})
                return None

            body = {
                "project_id": args.project_id,
                "client_id": project.project_client_id,
                "project_budget_hours": args.budget_hours,
            }
            return Plan(
                "project",
                project.scope(),
                (Step("update", WriteEndpoint.PROJECTS_UPDATE, body, verify, reconcile),),
            )

        return await kit.app.runner.mutate(
            ToolName.UPDATE_PROJECT,
            args.operation_id,
            args.model_dump(exclude={"operation_id"}),
            prepare,
        )

    register_tool(
        kit.server,
        kit.app,
        ToolName.UPDATE_PROJECT,
        Args,
        handler,
        description="Test-only float update.",
        destructive=True,
    )


def _budget_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "update_project",
        {"project_id": 71, "budget_hours": 12.5, "operation_id": "toolkit-operation-0001"},
        1,
        lambda fake: fake.seed_project(project_id=71, project_client_id=17, project_budget_hours=8),
        lambda fake, _s: sum(r.get("project_budget_hours") == 12.5 for r in fake.rows["projects"]),
        step_endpoints=("projects/update.php",),
        not_applicable=dict.fromkeys(
            (
                "scope_checks",
                "refusals",
                "body_keys",
                "client_id",
                "ref_steps",
                "satisfied_arguments",
                "coerced_arguments",
                "hidden_states",
                "embedded_seed",
            ),
            "only the verify_fields check is exercised here",
        ),
        kit=kit,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("compare", [True, False])
async def test_float_fields_are_altered_and_a_tool_that_skips_them_is_caught(
    compare: bool, tmp_path: Path
) -> None:
    kit = _make(tmp_path)
    kit.register_extra = lambda stack: _budget_tools(stack, compare)
    async with kit:
        case = _budget_case(kit)
        if compare:
            await run_mutation_suite(case, only="verify_fields")
        else:
            with pytest.raises(AssertionError, match=r"different project_budget_hours"):
                await run_mutation_suite(case, only="verify_fields")


@pytest.mark.anyio
async def test_an_unalterable_value_is_reported_as_a_kit_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.toolkit import checks

    kit = _make(tmp_path)
    kit.register_extra = lambda stack: _budget_tools(stack, True)
    async with kit:
        monkeypatch.setattr(
            checks, "_alter", lambda value: (_ for _ in ()).throw(TypeError("cannot alter x"))
        )
        with pytest.raises(AssertionError, match=r"KIT problem, not the tool"):
            await run_mutation_suite(_budget_case(kit), only="verify_fields")


def test_alter_handles_every_stored_type() -> None:
    from decimal import Decimal

    from tests.toolkit.checks import _alter

    assert _alter(12.5) == 13.5
    assert _alter(Decimal("2.50")) == Decimal("3.50")
    assert _alter(True) is False
    assert _alter(None) == "~"
    assert _alter(3) == 4
    assert _alter("a") == "~a~"
    for bad in (float("nan"), float("inf"), [1], {"a": 1}):
        with pytest.raises(TypeError):
            _alter(bad)


@pytest.mark.anyio
async def test_a_step_that_carries_an_mcp_ref_cannot_be_not_applicable(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        honest = CASES["add_internal_note"](kit)
        hiding = replace(
            honest, ref_steps=(), not_applicable={**honest.not_applicable, "ref_steps": "none"}
        )
        with pytest.raises(AssertionError, match=r"ref_declared: \[ref-declared\] step 0"):
            await run_mutation_suite(hiding, only="ref_declared")
        await run_mutation_suite(honest, only="ref_declared")


@pytest.mark.anyio
async def test_a_case_cannot_skip_the_expected_updated_at_checks(tmp_path: Path) -> None:
    async with _make(tmp_path) as kit:
        case = replace(CASES["update_work_package"](kit), updated_row=None)
        with pytest.raises(AssertionError, match=r"must supply updated_row"):
            await run_mutation_suite(case, only="expected_right")
        base = CASES["update_work_package"](kit)
        no_scope = replace(
            base, scope_checks=(), not_applicable={**base.not_applicable, "scope_checks": "x"}
        )
        with pytest.raises(AssertionError, match=r"needs scope_checks"):
            await run_mutation_suite(no_scope, only="expected_hidden")


@pytest.mark.anyio
async def test_a_case_must_state_the_embedded_items_or_say_why_not(tmp_path: Path) -> None:
    async with _make(tmp_path, **PROJECT_SCOPES) as kit:
        case = CASES["update_project"](kit)
        silent = replace(case, embedded_seed=None)
        with pytest.raises(ValueError, match="embedded_seed"):
            await run_mutation_suite(silent, only="annotations")
        blind = replace(case, embedded_hidden_strings=(), embedded_hidden_numbers=())
        with pytest.raises(AssertionError, match="needs embedded_hidden_strings"):
            await run_mutation_suite(blind, only="embedded_mutation")


@pytest.mark.anyio
async def test_the_annotations_table_covers_every_tool_and_reads_are_read_only(
    tmp_path: Path,
) -> None:
    from tests.toolkit.annotations import EXPECTED_DESTRUCTIVE

    assert set(EXPECTED_DESTRUCTIVE) == {tool.value for tool in ToolName}
    for tool in ToolName:
        if tool not in MUTATIONS:
            assert EXPECTED_DESTRUCTIVE[tool.value] is False, tool
    async with _make(tmp_path) as kit:
        await run_read_suite(CASES["get_ticket"](kit), only="read_annotations")
        unknown = replace(CASES["add_internal_note"](kit), tool="not_a_tool")
        with pytest.raises(AssertionError, match="not in the annotations table"):
            await run_mutation_suite(unknown, only="annotations")
