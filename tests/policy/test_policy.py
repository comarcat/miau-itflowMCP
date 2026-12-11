from __future__ import annotations

from types import SimpleNamespace

import pytest

from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import MUTATIONS, Identity, Role, Scope, ToolName, role_allows
from miautrix_itflow_mcp.policy import DefaultPolicy


class Projects:
    def __init__(self, ids: frozenset[int] = frozenset()) -> None:
        self.ids = ids

    def is_created_by_mcp(self, project_id: int) -> bool:
        return project_id in self.ids


def policy(*, clients=frozenset({0, 10}), projects=None, read_only=False, created=frozenset()):
    settings = SimpleNamespace(
        allowed_client_ids=clients,
        allowed_project_ids=projects,
        read_only=read_only,
    )
    return DefaultPolicy(settings, Projects(created))


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("tool", list(ToolName))
def test_role_table_is_enforced(role, tool) -> None:
    subject = policy()
    identity = Identity("fake", role, frozenset({0, 10}), frozenset({1}), frozenset({2}))
    if role_allows(role, tool):
        subject.authorize_tool(identity, tool)
    else:
        with pytest.raises(AppError) as caught:
            subject.authorize_tool(identity, tool)
        assert caught.value.code is ErrorCode.FORBIDDEN


def test_owner_cannot_approve_and_read_only_blocks_every_mutation() -> None:
    owner = Identity("owner", Role.OWNER, frozenset({0}))
    subject = policy(read_only=True)
    subject.authorize_tool(owner, ToolName.GET_TICKET)
    for tool in MUTATIONS:
        with pytest.raises(AppError):
            subject.authorize_tool(owner, tool)


@pytest.mark.parametrize(
    ("scope", "allowed_clients", "allowed_projects", "identity", "created", "expected"),
    [
        (
            Scope(1),
            frozenset({0}),
            None,
            Identity("x", Role.READER, frozenset({0})),
            frozenset(),
            False,
        ),
        (
            Scope(0),
            frozenset({0}),
            None,
            Identity("x", Role.READER, frozenset({1})),
            frozenset(),
            False,
        ),
        (
            Scope(0),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.READER, frozenset({0}), frozenset(), frozenset()),
            frozenset(),
            True,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.READER, frozenset({0})),
            frozenset(),
            False,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.ORCHESTRATOR, frozenset({0})),
            frozenset({8}),
            True,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.OWNER, frozenset({0}), frozenset(), frozenset()),
            frozenset({8}),
            True,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.EXECUTOR, frozenset({0}), frozenset(), frozenset({2})),
            frozenset({8}),
            False,
        ),
        (
            Scope(0, project_id=8, ticket_id=2),
            frozenset({0}),
            frozenset({8}),
            Identity("x", Role.EXECUTOR, frozenset({0}), frozenset({9}), frozenset({2})),
            frozenset(),
            True,
        ),
        (
            Scope(0, ticket_id=2),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.EXECUTOR, frozenset({0}), None, frozenset({2})),
            frozenset(),
            True,
        ),
        (
            Scope(0, ticket_id=2),
            frozenset({0}),
            frozenset({7}),
            Identity("x", Role.READER, frozenset({0})),
            frozenset(),
            False,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            None,
            Identity(
                "x",
                Role.READER,
                frozenset(
                    {0},
                ),
                frozenset({9}),
                frozenset({2}),
            ),
            frozenset(),
            False,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            None,
            Identity("x", Role.READER, frozenset({0}), frozenset({8}), frozenset({2})),
            frozenset(),
            True,
        ),
        (
            Scope(0, project_id=8),
            frozenset({0}),
            None,
            Identity("x", Role.READER, frozenset({0}), None, frozenset({2})),
            frozenset(),
            False,
        ),
    ],
)
def test_scope_rules(scope, allowed_clients, allowed_projects, identity, created, expected) -> None:
    subject = policy(clients=allowed_clients, projects=allowed_projects, created=created)
    assert subject.allows(identity, scope) is expected
    if not expected:
        with pytest.raises(AppError) as caught:
            subject.authorize_scope(identity, ToolName.GET_TICKET, scope)
        assert caught.value.code is ErrorCode.NOT_FOUND


def test_scope_requires_global_client_allowlist_even_when_identity_allows_client() -> None:
    subject = policy(clients=frozenset({0}))
    identity = Identity("fake", Role.ORCHESTRATOR, frozenset({0, 10}))
    scope = Scope(10)
    assert not subject.allows(identity, scope)
    with pytest.raises(AppError) as caught:
        subject.authorize_scope(identity, ToolName.GET_TICKET, scope)
    assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.parametrize("role", [Role.ORCHESTRATOR, Role.OWNER])
def test_created_project_exception_is_available_to_orchestrator_and_owner(role) -> None:
    subject = policy(clients=frozenset({0}), projects=frozenset({7}), created=frozenset({8}))
    identity = Identity("restricted", role, frozenset({0}), project_ids=frozenset({7}))
    assert subject.allows(identity, Scope(0, project_id=8))
