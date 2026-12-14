"""W01-W08: the consolidated work breakdown, and whether the tree it draws is true.

A WBS read is only worth having if its shape can be trusted. These tests are mostly about
the ways a tree can lie: a ticket filed under the wrong phase, a ticket with no phase
quietly dropped, a task attached to the wrong ticket, a truncated list presented as
complete, or a branch the caller is not allowed to see showing up anyway.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Role

pytestmark = pytest.mark.anyio


def _phase(kit: ToolKit, project_id: int, name: str, order: int) -> int:
    row = kit.fake.seed(
        "project_phases",
        project_phase_project_id=project_id,
        project_phase_name=name,
        project_phase_order=order,
    )
    return int(row["project_phase_id"])


async def test_the_whole_tree_comes_back_in_one_call(tmp_path: Path) -> None:
    """W01: project, phases, tickets and tasks, with the ticket under its own phase."""
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17, project_name="Structured")
        project_id = int(project["project_id"])
        design = _phase(kit, project_id, "Design", 1)
        build = _phase(kit, project_id, "Build", 2)

        first = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=project_id, ticket_project_phase_id=design
        )
        second = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=project_id, ticket_project_phase_id=build
        )
        kit.fake.seed_task(task_ticket_id=int(first["ticket_id"]), task_name="Sketch")
        kit.fake.seed_task(task_ticket_id=int(first["ticket_id"]), task_name="Review")

        result = await kit.call("get_project_wbs", project_id=project_id)
        assert result.ok and result.data is not None
        data = result.data
        assert data["project_id"] == project_id
        assert data["complete"] is True
        assert data["ticket_count"] == 2

        by_name = {phase["project_phase_name"]: phase for phase in data["phases"]}
        assert [ticket["ticket_id"] for ticket in by_name["Design"]["tickets"]] == [
            int(first["ticket_id"])
        ]
        assert [ticket["ticket_id"] for ticket in by_name["Build"]["tickets"]] == [
            int(second["ticket_id"])
        ]
        design_ticket = by_name["Design"]["tickets"][0]
        assert design_ticket["task_count"] == 2
        assert {task["task_name"] for task in design_ticket["tasks"]} == {"Sketch", "Review"}
        assert by_name["Build"]["tickets"][0]["task_count"] == 0


async def test_a_ticket_without_a_phase_is_not_lost(tmp_path: Path) -> None:
    """W03: ITFlow stores 0 for "no phase", which is a state, not an error."""
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        _phase(kit, project_id, "Only phase", 1)
        loose = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=project_id)

        result = await kit.call("get_project_wbs", project_id=project_id)
        assert result.ok and result.data is not None
        unphased = [phase for phase in result.data["phases"] if phase["project_phase_id"] == 0]
        assert len(unphased) == 1
        assert [ticket["ticket_id"] for ticket in unphased[0]["tickets"]] == [
            int(loose["ticket_id"])
        ]
        assert result.data["ticket_count"] == 1


async def test_a_project_with_no_phases_still_returns_its_tickets(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=project_id)

        result = await kit.call("get_project_wbs", project_id=project_id)
        assert result.ok and result.data is not None
        assert len(result.data["phases"]) == 1
        assert result.data["phases"][0]["project_phase_id"] == 0
        assert result.data["ticket_count"] == 1


async def test_tasks_can_be_left_out_to_save_calls(tmp_path: Path) -> None:
    """W07: one ITFlow read instead of one per ticket, when the caller says so."""
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=project_id)
        kit.fake.seed_task(task_ticket_id=int(ticket["ticket_id"]), task_name="Unwanted")

        result = await kit.call("get_project_wbs", project_id=project_id, include_tasks=False)
        assert result.ok and result.data is not None
        node = result.data["phases"][0]["tickets"][0]
        assert "tasks" not in node
        assert "task_count" not in node


async def test_the_caller_only_sees_the_branches_it_may_see(tmp_path: Path) -> None:
    """W04: scope is applied at every level, not only at the project."""
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        phase = _phase(kit, project_id, "Shared", 1)
        mine = kit.fake.seed_ticket(
            ticket_client_id=17,
            ticket_project_id=project_id,
            ticket_project_phase_id=phase,
        )
        # A ticket of a client this identity may not touch: its own scope fails even
        # though its parent project passes, which is what proves the per-ticket filter.
        kit.fake.seed_ticket(
            ticket_client_id=18,
            ticket_project_id=project_id,
            ticket_project_phase_id=phase,
        )

        result = await kit.call("get_project_wbs", project_id=project_id)
        assert result.ok and result.data is not None
        visible = [
            ticket["ticket_id"]
            for phase_node in result.data["phases"]
            for ticket in phase_node["tickets"]
        ]
        assert visible == [int(mine["ticket_id"])]
        # And the tree says it is not the whole tree, rather than implying it is.
        assert result.data["complete"] is False
        assert result.warnings


async def test_a_project_outside_scope_is_not_found(tmp_path: Path) -> None:
    """W05: the same answer get_project gives, so the tool leaks no existence."""
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": [999]},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        result = await kit.call("get_project_wbs", project_id=int(project["project_id"]))
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND


async def test_a_ticket_naming_a_phase_the_project_lost_is_reported(tmp_path: Path) -> None:
    """W02: a mismatch is surfaced, not quietly reshuffled.

    ITFlow validates the phase on write, so this state means the phase was deleted in the
    UI afterwards. Hiding it would hide exactly the data problem an operator must see.
    """
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        orphan = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=project_id, ticket_project_phase_id=4242
        )

        result = await kit.call("get_project_wbs", project_id=project_id)
        assert result.ok and result.data is not None
        assert "inconsistencies" in result.data
        assert any("4242" in note for note in result.data["inconsistencies"])
        # It is still in the tree, under "no phase", rather than dropped.
        unphased = [phase for phase in result.data["phases"] if phase["project_phase_id"] == 0]
        assert [ticket["ticket_id"] for ticket in unphased[0]["tickets"]] == [
            int(orphan["ticket_id"])
        ]


async def test_the_wbs_tool_never_writes(tmp_path: Path) -> None:
    """W06: a read tool that writes is the worst kind of surprise."""
    from miautrix_itflow_mcp.models import MUTATIONS, ToolName

    assert ToolName.GET_PROJECT_WBS not in MUTATIONS
    async with ToolKit(
        tmp_path,
        role=Role.READER,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=int(project["project_id"]))
        before = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        result = await kit.call("get_project_wbs", project_id=int(project["project_id"]))
        assert result.ok
        after = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        assert after == before, "the WBS read posted to ITFlow"
