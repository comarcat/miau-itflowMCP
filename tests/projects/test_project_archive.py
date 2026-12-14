"""1.8: archiving a project, the one lifecycle pair the owner handed to agents (D-67).

ITFlow exposes five project lifecycle endpoints. Two are here. The other three are not,
and the first test in this file is about that absence: completing a project is closing it
and reopening undoes a closure, which D-62 reserves for the owner, and deleting cannot be
undone. Archiving is the reversible one, which is exactly why it is the one delegated.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import MUTATION_MIN_ROLE, Role, ToolName

pytestmark = pytest.mark.anyio


def test_closing_and_deleting_a_project_are_not_reachable_at_all() -> None:
    """Not a style check: these are the operations the owner kept, or forbade outright."""
    from miautrix_itflow_mcp.endpoints import WriteEndpoint

    paths = {endpoint.value for endpoint in WriteEndpoint}
    assert "projects/complete.php" not in paths
    assert "projects/reopen.php" not in paths
    assert "projects/delete.php" not in paths
    assert {tool.value for tool in ToolName}.isdisjoint(
        {"complete_project", "reopen_project", "delete_project"}
    )


def test_both_archive_tools_need_orchestrator() -> None:
    assert MUTATION_MIN_ROLE[ToolName.ARCHIVE_PROJECT] is Role.ORCHESTRATOR
    assert MUTATION_MIN_ROLE[ToolName.UNARCHIVE_PROJECT] is Role.ORCHESTRATOR


async def test_archiving_then_unarchiving_restores_the_project(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17, project_name="Round trip")
        project_id = int(project["project_id"])

        archived = await kit.call(
            "archive_project", project_id=project_id, operation_id="wbs-archive-001"
        )
        assert archived.ok, archived.error
        assert kit.fake.rows["projects"][0]["project_archived_at"] is not None

        restored = await kit.call(
            "unarchive_project", project_id=project_id, operation_id="wbs-unarchive-001"
        )
        assert restored.ok, restored.error
        assert kit.fake.rows["projects"][0]["project_archived_at"] is None


async def test_asking_for_the_state_it_already_has_posts_nothing(tmp_path: Path) -> None:
    """Idempotent by state, not by retry: a satisfied plan makes no POST at all."""
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        project_id = int(project["project_id"])
        await kit.call("archive_project", project_id=project_id, operation_id="wbs-archive-002")
        posts_before = [entry for entry in kit.fake.requests if entry["method"] == "POST"]

        again = await kit.call(
            "archive_project", project_id=project_id, operation_id="wbs-archive-003"
        )
        assert again.ok, again.error
        posts_after = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        assert posts_after == posts_before, "archiving twice posted twice"


async def test_a_completed_project_is_not_archived_through_the_mcp(tmp_path: Path) -> None:
    """A completed project is the owner's state; moving it would step on his decision."""
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(
            project_client_id=17, project_completed_at="2026-12-01 10:00:00"
        )
        result = await kit.call(
            "archive_project",
            project_id=int(project["project_id"]),
            operation_id="wbs-archive-004",
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.PRECONDITION_FAILED
        assert kit.fake.rows["projects"][0].get("project_archived_at") in (None, "")


async def test_an_executor_may_not_archive(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.EXECUTOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        result = await kit.call(
            "archive_project",
            project_id=int(project["project_id"]),
            operation_id="wbs-archive-005",
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.FORBIDDEN


async def test_a_project_outside_scope_cannot_be_archived(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": [999]},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        result = await kit.call(
            "archive_project",
            project_id=int(project["project_id"]),
            operation_id="wbs-archive-006",
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND
        assert kit.fake.rows["projects"][0].get("project_archived_at") in (None, "")


async def test_unarchiving_a_project_that_is_not_archived_posts_nothing(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": list(range(1, 101))},
    ) as kit:
        project = kit.fake.seed_project(project_client_id=17)
        posts_before = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        result = await kit.call(
            "unarchive_project",
            project_id=int(project["project_id"]),
            operation_id="wbs-unarchive-002",
        )
        assert result.ok, result.error
        posts_after = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        assert posts_after == posts_before
