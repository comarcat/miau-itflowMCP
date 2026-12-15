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
    # The exception is for an identity that writes project_ids = []: it claims no project
    # of its own and asks for what this server creates. That is how claude-pm and
    # claude-orchestrator are configured. This test used to pass project_ids=frozenset({7})
    # and assert project 8 was allowed anyway, which is exactly the hole ERR-058 closed;
    # the case it really meant to cover is this one.
    subject = policy(clients=frozenset({0}), projects=frozenset({7, 8}), created=frozenset({8}))
    identity = Identity("names-nothing", role, frozenset({0}), project_ids=frozenset())
    assert subject.allows(identity, Scope(0, project_id=8))


@pytest.mark.parametrize("role", list(Role))
def test_an_explicit_project_list_is_not_widened_by_the_created_exception(role) -> None:
    # ERR-058, measured in production: claude-mail had project_ids = [2] and reached every
    # ticket of project 1, because this MCP had created project 1. An allowlist that stops
    # meaning itself as soon as the server creates a project is not an allowlist.
    subject = policy(clients=frozenset({0}), created=frozenset({1}))
    identity = Identity("names-two", role, frozenset({0}), project_ids=frozenset({2}))
    assert subject.allows(identity, Scope(0, project_id=2))
    assert not subject.allows(identity, Scope(0, project_id=1))
    assert not subject.allows(identity, Scope(0, project_id=1, ticket_id=6))
    with pytest.raises(AppError) as caught:
        subject.authorize_scope(identity, ToolName.UPDATE_WORK_PACKAGE, Scope(0, project_id=1))
    assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.parametrize("role", list(Role))
def test_a_ticket_only_identity_does_not_get_whole_created_projects(role) -> None:
    # ARCHITECTURE.md point 4 already said "con solo ticket_ids no ve proyectos completos".
    # Before ERR-058 the code disagreed with that sentence whenever the MCP had created the
    # project.
    subject = policy(clients=frozenset({0}), created=frozenset({1}))
    identity = Identity("one-ticket", role, frozenset({0}), ticket_ids=frozenset({6}))
    assert subject.allows(identity, Scope(0, project_id=1, ticket_id=6))
    assert not subject.allows(identity, Scope(0, project_id=1))
    assert not subject.allows(identity, Scope(0, project_id=1, ticket_id=7))


def test_public_reply_gate_requires_global_and_explicit_identity_permission() -> None:
    subject = policy(clients=frozenset({0, 10}), projects=frozenset({7}))
    identity = Identity("agent", Role.ORCHESTRATOR, frozenset({10}), project_ids=frozenset({7}))
    scope = Scope(10, project_id=7, ticket_id=70)
    subject.authorize_public_reply(
        identity,
        scope,
        globally_enabled=True,
        permission_enabled=True,
        allowed_client_ids=frozenset(),
    )
    for global_enabled, permission_enabled in ((False, True), (True, False)):
        with pytest.raises(AppError) as caught:
            subject.authorize_public_reply(
                identity,
                scope,
                globally_enabled=global_enabled,
                permission_enabled=permission_enabled,
                allowed_client_ids=frozenset(),
            )
        assert caught.value.code is ErrorCode.FORBIDDEN


def test_public_reply_scope_uses_existing_err058_policy_and_client_allowlist() -> None:
    subject = policy(clients=frozenset({0, 10}), projects=frozenset({7}), created=frozenset({8}))
    identity = Identity(
        "project-two", Role.ORCHESTRATOR, frozenset({10}), project_ids=frozenset({7})
    )
    for scope, allowed_clients in (
        (Scope(10, project_id=8, ticket_id=80), frozenset()),
        (Scope(0, project_id=7, ticket_id=70), frozenset()),
        (Scope(10, project_id=7, ticket_id=70), frozenset({0})),
    ):
        with pytest.raises(AppError) as caught:
            subject.authorize_public_reply(
                identity,
                scope,
                globally_enabled=True,
                permission_enabled=True,
                allowed_client_ids=allowed_clients,
            )
        assert caught.value.code is ErrorCode.NOT_FOUND


def test_global_kb_scope_requires_exact_explicit_identity_grant() -> None:
    subject = policy(clients=frozenset({0, 10}))
    scope = Scope(0, global_scope=True)
    for tool in (
        ToolName.CREATE_KB_ARTICLE,
        ToolName.UPDATE_KB_ARTICLE,
        ToolName.ARCHIVE_KB_ARTICLE,
        ToolName.UNARCHIVE_KB_ARTICLE,
    ):
        granted = Identity(
            "kb-agent", Role.ORCHESTRATOR, frozenset(), allowed_tools=frozenset({tool})
        )
        subject.authorize_scope(granted, tool, scope)
        for identity in (
            Identity("default", Role.ORCHESTRATOR, frozenset({0})),
            Identity("empty", Role.ORCHESTRATOR, frozenset(), allowed_tools=frozenset()),
            Identity(
                "denied",
                Role.ORCHESTRATOR,
                frozenset(),
                allowed_tools=frozenset({tool}),
                denied_tools=frozenset({tool}),
            ),
            Identity("reader", Role.READER, frozenset(), allowed_tools=frozenset({tool})),
        ):
            with pytest.raises(AppError) as caught:
                subject.authorize_scope(identity, tool, scope)
            assert caught.value.code is ErrorCode.NOT_FOUND

    granted = Identity(
        "kb-agent",
        Role.ORCHESTRATOR,
        frozenset(),
        allowed_tools=frozenset({ToolName.CREATE_KB_ARTICLE}),
    )
    with pytest.raises(AppError):
        subject.authorize_scope(granted, ToolName.CREATE_DOCUMENT, scope)
    assert not subject.allows(granted, scope)
    with pytest.raises(AppError):
        subject.authorize_scope(granted, ToolName.CREATE_KB_ARTICLE, Scope(0))
