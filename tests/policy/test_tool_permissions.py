"""I07: per-identity tool permissions that can only narrow, never widen.

Until 1.7 permission came from the role and nothing else: two agents with the same role
could call exactly the same tools, so "this orchestrator may create tickets but must never
resolve them" had no way to be expressed except by inventing a role.

The property that matters is not that narrowing works -- that is easy -- but that widening
is **impossible**. These tests try to widen in every way the data model allows and assert
that none of them work.
"""

from __future__ import annotations

import pytest

from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import (
    MUTATION_MIN_ROLE,
    ROLE_TOOLS,
    Identity,
    Role,
    ToolName,
    identity_allows,
    tools_for_identity,
)


def _identity(
    role: Role,
    *,
    allowed: frozenset[ToolName] | None = None,
    denied: frozenset[ToolName] = frozenset(),
) -> Identity:
    return Identity(
        name="probe",
        role=role,
        client_ids=frozenset({0}),
        allowed_tools=allowed,
        denied_tools=denied,
    )


def test_an_identity_without_lists_gets_exactly_its_role() -> None:
    for role in Role:
        assert tools_for_identity(_identity(role)) == ROLE_TOOLS[role]


def test_an_allowlist_narrows_to_the_intersection() -> None:
    identity = _identity(
        Role.ORCHESTRATOR,
        allowed=frozenset({ToolName.GET_TICKET, ToolName.ADD_INTERNAL_NOTE}),
    )
    assert tools_for_identity(identity) == {ToolName.GET_TICKET, ToolName.ADD_INTERNAL_NOTE}


def test_a_denial_wins_over_the_role() -> None:
    """D-62's shape: an orchestrator that may do everything except close things."""
    identity = _identity(
        Role.ORCHESTRATOR,
        denied=frozenset({ToolName.RESOLVE_WORK_PACKAGE, ToolName.COMPLETE_TASK}),
    )
    granted = tools_for_identity(identity)
    assert ToolName.RESOLVE_WORK_PACKAGE not in granted
    assert ToolName.COMPLETE_TASK not in granted
    assert ToolName.CREATE_WORK_PACKAGE in granted, "the denial narrowed more than it was asked"


def test_a_denial_wins_over_its_own_allowlist() -> None:
    identity = _identity(
        Role.ORCHESTRATOR,
        allowed=frozenset({ToolName.CREATE_TASK, ToolName.COMPLETE_TASK}),
        denied=frozenset({ToolName.COMPLETE_TASK}),
    )
    assert tools_for_identity(identity) == {ToolName.CREATE_TASK}


# --------------------------------------------------------- widening must be impossible


def test_an_allowlist_cannot_grant_a_tool_the_role_lacks() -> None:
    """A reader that names every mutating tool is still a reader."""
    identity = _identity(Role.READER, allowed=frozenset(ToolName))
    granted = tools_for_identity(identity)
    assert granted == ROLE_TOOLS[Role.READER]
    for tool in MUTATION_MIN_ROLE:
        assert tool not in granted, f"{tool} was granted to a reader by its own allowlist"


def test_no_role_can_be_widened_by_any_list_whatsoever() -> None:
    """Exhaustive: every role, every tool, asserted against the role's own set."""
    for role in Role:
        for tool in ToolName:
            identity = _identity(role, allowed=frozenset({tool}))
            assert tools_for_identity(identity) <= ROLE_TOOLS[role]
            if tool not in ROLE_TOOLS[role]:
                assert not identity_allows(identity, tool)


def test_an_empty_allowlist_means_no_tools_at_all() -> None:
    """Empty is honoured rather than treated as "unset": None is how you say unset."""
    identity = _identity(Role.OWNER, allowed=frozenset())
    assert tools_for_identity(identity) == frozenset()
    assert not identity_allows(identity, ToolName.ITFLOW_HEALTH)


def test_none_and_empty_are_different() -> None:
    assert tools_for_identity(_identity(Role.READER, allowed=None)) == ROLE_TOOLS[Role.READER]
    assert tools_for_identity(_identity(Role.READER, allowed=frozenset())) == frozenset()


# --------------------------------------------------------------- through the real policy


def test_the_policy_enforces_the_narrowed_set(monkeypatch: pytest.MonkeyPatch) -> None:
    from miautrix_itflow_mcp.policy import DefaultPolicy

    class _Projects:
        def is_created_by_mcp(self, project_id: int) -> bool:
            del project_id
            return False

    class _Settings:
        read_only = False
        allowed_client_ids = frozenset({0})
        allowed_project_ids = None

    del monkeypatch
    policy = DefaultPolicy(_Settings(), _Projects())  # type: ignore[arg-type]
    narrowed = _identity(Role.ORCHESTRATOR, denied=frozenset({ToolName.RESOLVE_WORK_PACKAGE}))

    # The tool it kept still works.
    policy.authorize_tool(narrowed, ToolName.CREATE_WORK_PACKAGE)

    with pytest.raises(AppError) as raised:
        policy.authorize_tool(narrowed, ToolName.RESOLVE_WORK_PACKAGE)
    assert raised.value.code is ErrorCode.FORBIDDEN
    # The message must not say which rule stopped it: role, allowlist, denial and
    # read-only mode all produce the same sentence, so a caller cannot map the policy.
    assert str(raised.value.message) == "This operation is not permitted."


def test_the_denial_message_is_the_same_one_a_plain_reader_gets() -> None:
    from miautrix_itflow_mcp.policy import DefaultPolicy

    class _Projects:
        def is_created_by_mcp(self, project_id: int) -> bool:
            del project_id
            return False

    class _Settings:
        read_only = False
        allowed_client_ids = frozenset({0})
        allowed_project_ids = None

    policy = DefaultPolicy(_Settings(), _Projects())  # type: ignore[arg-type]
    messages = set()
    for identity, tool in (
        (_identity(Role.READER), ToolName.CREATE_TASK),
        (
            _identity(Role.ORCHESTRATOR, denied=frozenset({ToolName.CREATE_TASK})),
            ToolName.CREATE_TASK,
        ),
        (
            _identity(Role.ORCHESTRATOR, allowed=frozenset({ToolName.GET_TICKET})),
            ToolName.CREATE_TASK,
        ),
    ):
        with pytest.raises(AppError) as raised:
            policy.authorize_tool(identity, tool)
        messages.add(str(raised.value.message))
    assert len(messages) == 1, messages
