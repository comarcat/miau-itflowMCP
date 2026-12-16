"""Tool catalogue, role table and result invariants."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamUncertain
from miautrix_itflow_mcp.models import (
    LOCAL_WRITE_MIN_ROLE,
    LOCAL_WRITES,
    MUTATION_MIN_ROLE,
    MUTATIONS,
    READ_TOOLS,
    ROLE_TOOLS,
    ErrorInfo,
    Role,
    ToolName,
    ToolResult,
    Verification,
    role_allows,
)

EXECUTOR_TOOLS = {
    ToolName.ADD_INTERNAL_NOTE,
    ToolName.LOG_WORK,
    ToolName.REPORT_BLOCKER,
    ToolName.REQUEST_APPROVAL,
    ToolName.COMPLETE_TASK,
    # 1.11: these change this server's own state, not ITFlow's, so they are local
    # writes rather than mutations -- but an executor is the role that does the work,
    # so it is the role that claims it.
    ToolName.CLAIM_WORK_PACKAGE,
    ToolName.RELEASE_WORK_PACKAGE,
    ToolName.HANDOVER_WORK_PACKAGE,
    ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS,
}


def test_there_are_exactly_47_tools() -> None:
    """The count is asserted on purpose: adding a tool is never incidental.

    Thirty-two after 1.8 added ``get_project_wbs``, ``archive_project`` and
    ``unarchive_project``; thirty-five after 1.9 step 1 added ``list_contacts``,
    ``list_assets`` and ``list_software``, and thirty-seven once it added
    ``list_kb_articles`` and ``list_categories``; forty-one once 1.11 added the four
    work-claim tools. The second line matters more than the first:
    Forty-seven includes the ID-only 1.10 credential metadata request. Two tools with the
    same public name would shadow each other in a client's listing with no error anywhere.
    """
    assert len(ToolName) == 47
    assert len({t.value for t in ToolName}) == 47


def test_every_mutation_has_a_role_entry_and_readers_have_none() -> None:
    assert set(MUTATION_MIN_ROLE) == MUTATIONS
    assert MUTATIONS.isdisjoint(READ_TOOLS)
    assert set(ToolName) == MUTATIONS | LOCAL_WRITES | READ_TOOLS
    assert not any(t in MUTATION_MIN_ROLE for t in READ_TOOLS)
    assert ToolName.PREPARE_PROJECT_CLOSURE in READ_TOOLS
    assert len(MUTATIONS) == 24


def test_1_9_adds_public_replies_and_global_kb_writes() -> None:
    expected = {
        ToolName.SEND_PUBLIC_REPLY,
        ToolName.CREATE_KB_ARTICLE,
        ToolName.UPDATE_KB_ARTICLE,
        ToolName.ARCHIVE_KB_ARTICLE,
        ToolName.UNARCHIVE_KB_ARTICLE,
    }
    assert expected <= MUTATIONS
    assert all(MUTATION_MIN_ROLE[tool] is Role.ORCHESTRATOR for tool in expected)


def test_a_local_write_is_not_a_mutation_and_is_not_a_read() -> None:
    """1.11 split the two kinds of change, and 1.10 added one local metadata request.

    A mutation reaches ITFlow and needs an operation_id so a POST that may have landed is
    reconciled instead of repeated. A local write is one serialized transaction here and
    needs none. Collapsing them in either direction would either demand ceremony a claim
    cannot use, or let an ITFlow write skip reconciliation.
    """
    assert MUTATIONS.isdisjoint(LOCAL_WRITES)
    assert LOCAL_WRITES.isdisjoint(READ_TOOLS)
    assert set(LOCAL_WRITE_MIN_ROLE) == LOCAL_WRITES
    assert len(LOCAL_WRITES) == 4
    # Listing claims changes nothing, so it stays a read.
    assert ToolName.LIST_WORK_CLAIMS in READ_TOOLS


def test_role_table_matches_architecture_section_6() -> None:
    assert ROLE_TOOLS[Role.READER] == READ_TOOLS
    assert ROLE_TOOLS[Role.EXECUTOR] == READ_TOOLS | EXECUTOR_TOOLS
    assert ROLE_TOOLS[Role.ORCHESTRATOR] == set(ToolName)
    assert ROLE_TOOLS[Role.OWNER] == set(ToolName)
    assert not role_allows(Role.READER, ToolName.LOG_WORK)
    assert not role_allows(Role.EXECUTOR, ToolName.CREATE_PROJECT)
    assert role_allows(Role.ORCHESTRATOR, ToolName.RESOLVE_WORK_PACKAGE)


def test_every_create_update_tool_needs_orchestrator() -> None:
    for tool in ToolName:
        if tool.startswith(("create_", "update_")):
            assert MUTATION_MIN_ROLE[tool] is Role.ORCHESTRATOR


def test_tool_result_ok_and_error_are_exclusive() -> None:
    info = ErrorInfo(code=ErrorCode.NOT_FOUND, message="x")
    with pytest.raises(ValidationError):
        ToolResult(ok=True, error=info)
    with pytest.raises(ValidationError):
        ToolResult(ok=False)
    assert ToolResult(ok=True).verification is Verification.NOT_APPLICABLE


def test_failure_from_app_error() -> None:
    result = ToolResult.failure(AppError(ErrorCode.FORBIDDEN, "nope"), "op-12345678")
    assert not result.ok and result.error is not None
    assert result.error.code is ErrorCode.FORBIDDEN
    assert result.operation_id == "op-12345678"


def test_uncertain_errors_are_never_retryable() -> None:
    error = UpstreamUncertain()
    assert error.code is ErrorCode.OUTCOME_UNKNOWN
    assert error.retryable is False


def test_tool_result_warnings_default_empty_and_allowed_on_success_and_failure() -> None:
    assert ToolResult(ok=True).warnings == ()
    assert ToolResult(ok=True, warnings=("a", "b")).warnings == ("a", "b")
    failed = ToolResult.failure(AppError(ErrorCode.FORBIDDEN, "nope"), "op-12345678", ("w",))
    assert failed.warnings == ("w",) and not failed.ok
    assert ToolResult.failure(AppError(ErrorCode.FORBIDDEN, "nope")).warnings == ()
    assert ToolResult.model_json_schema()["properties"]["warnings"]["type"] == "array"
    assert ToolResult(ok=True, warnings=("a",)).model_dump(mode="json")["warnings"] == ["a"]
