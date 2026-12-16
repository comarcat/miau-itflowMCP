"""Core value types: roles, tools, identity, scope and the tool result (frozen contract)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from .errors import AppError, ErrorCode


class Role(StrEnum):
    """Role of an MCP identity, from least to most privileged."""

    READER = "reader"
    EXECUTOR = "executor"
    ORCHESTRATOR = "orchestrator"
    OWNER = "owner"


ROLE_RANK: Mapping[Role, int] = MappingProxyType(
    {Role.READER: 0, Role.EXECUTOR: 1, Role.ORCHESTRATOR: 2, Role.OWNER: 3}
)
"""Privilege order. ``owner`` cannot approve gates either: nobody can, through the MCP."""


class ToolName(StrEnum):
    """The 47 MCP tools. Values are the public tool names."""

    ITFLOW_HEALTH = "itflow_health"
    LIST_CLIENTS = "list_clients"
    LIST_PROJECTS = "list_projects"
    GET_PROJECT = "get_project"
    LIST_PROJECT_TICKETS = "list_project_tickets"
    GET_PROJECT_STATUS = "get_project_status"
    GET_PROJECT_WBS = "get_project_wbs"
    ARCHIVE_PROJECT = "archive_project"
    UNARCHIVE_PROJECT = "unarchive_project"
    CREATE_PROJECT = "create_project"
    UPDATE_PROJECT = "update_project"
    APPLY_PROJECT_TEMPLATE = "apply_project_template"
    GET_TICKET = "get_ticket"
    CREATE_WORK_PACKAGE = "create_work_package"
    UPDATE_WORK_PACKAGE = "update_work_package"
    RESOLVE_WORK_PACKAGE = "resolve_work_package"
    LIST_TASKS = "list_tasks"
    GET_APPROVAL_STATUS = "get_approval_status"
    CREATE_TASK = "create_task"
    UPDATE_TASK = "update_task"
    COMPLETE_TASK = "complete_task"
    ADD_INTERNAL_NOTE = "add_internal_note"
    SEND_PUBLIC_REPLY = "send_public_reply"
    LOG_WORK = "log_work"
    REPORT_BLOCKER = "report_blocker"
    REQUEST_APPROVAL = "request_approval"
    LIST_DOCUMENTS = "list_documents"
    CREATE_DOCUMENT = "create_document"
    UPDATE_DOCUMENT = "update_document"
    # 1.9 adds service-desk reads and narrowly granted global KB mutations. No 1.9 write
    # changes a contact, an asset or a software record.
    LIST_CONTACTS = "list_contacts"
    LIST_ASSETS = "list_assets"
    LIST_SOFTWARE = "list_software"
    LIST_KB_ARTICLES = "list_kb_articles"
    CREATE_KB_ARTICLE = "create_kb_article"
    UPDATE_KB_ARTICLE = "update_kb_article"
    ARCHIVE_KB_ARTICLE = "archive_kb_article"
    UNARCHIVE_KB_ARTICLE = "unarchive_kb_article"
    LIST_CATEGORIES = "list_categories"
    # 1.11, coordination between agents. These change state in **this server**, never in
    # ITFlow: see LOCAL_WRITES.
    CLAIM_WORK_PACKAGE = "claim_work_package"
    RELEASE_WORK_PACKAGE = "release_work_package"
    HANDOVER_WORK_PACKAGE = "handover_work_package"
    LIST_WORK_CLAIMS = "list_work_claims"
    LIST_CREDENTIALS = "list_credentials"
    CREATE_CREDENTIAL = "create_credential"
    UPDATE_CREDENTIAL = "update_credential"
    REQUEST_CREDENTIAL_METADATA_ACCESS = "request_credential_metadata_access"
    PREPARE_PROJECT_CLOSURE = "prepare_project_closure"


# Minimum role for each mutating tool (ARCHITECTURE.md section 6). This is the single
# source of truth: the policy reads it and must not retype it. Tools absent from this
# mapping are reads (``prepare_project_closure`` included) and every role may call them.
MUTATION_MIN_ROLE: Mapping[ToolName, Role] = MappingProxyType(
    {
        ToolName.ADD_INTERNAL_NOTE: Role.EXECUTOR,
        ToolName.SEND_PUBLIC_REPLY: Role.ORCHESTRATOR,
        ToolName.LOG_WORK: Role.EXECUTOR,
        ToolName.REPORT_BLOCKER: Role.EXECUTOR,
        ToolName.REQUEST_APPROVAL: Role.EXECUTOR,
        ToolName.COMPLETE_TASK: Role.EXECUTOR,
        ToolName.CREATE_PROJECT: Role.ORCHESTRATOR,
        ToolName.UPDATE_PROJECT: Role.ORCHESTRATOR,
        ToolName.APPLY_PROJECT_TEMPLATE: Role.ORCHESTRATOR,
        ToolName.ARCHIVE_PROJECT: Role.ORCHESTRATOR,
        ToolName.UNARCHIVE_PROJECT: Role.ORCHESTRATOR,
        ToolName.CREATE_WORK_PACKAGE: Role.ORCHESTRATOR,
        ToolName.UPDATE_WORK_PACKAGE: Role.ORCHESTRATOR,
        ToolName.RESOLVE_WORK_PACKAGE: Role.ORCHESTRATOR,
        ToolName.CREATE_TASK: Role.ORCHESTRATOR,
        ToolName.UPDATE_TASK: Role.ORCHESTRATOR,
        ToolName.CREATE_DOCUMENT: Role.ORCHESTRATOR,
        ToolName.UPDATE_DOCUMENT: Role.ORCHESTRATOR,
        ToolName.CREATE_KB_ARTICLE: Role.ORCHESTRATOR,
        ToolName.UPDATE_KB_ARTICLE: Role.ORCHESTRATOR,
        ToolName.ARCHIVE_KB_ARTICLE: Role.ORCHESTRATOR,
        ToolName.UNARCHIVE_KB_ARTICLE: Role.ORCHESTRATOR,
        ToolName.CREATE_CREDENTIAL: Role.ORCHESTRATOR,
        ToolName.UPDATE_CREDENTIAL: Role.ORCHESTRATOR,
    }
)

MUTATIONS: frozenset[ToolName] = frozenset(MUTATION_MIN_ROLE)
"""Tools that write to ITFlow. All of them are blocked while ``MCP_READ_ONLY`` is true."""

# Minimum role for each tool that changes state in **this server** and not in ITFlow
# (1.11). They are kept apart from MUTATIONS because the difference is real: a mutation
# goes through reservation, a POST that is never retried, and a re-read, and it needs an
# operation_id so a replay cannot write twice. A claim is one serialized SQLite
# transaction, so a second identical call is simply the same answer and there is nothing
# to reconcile. What they share with a mutation is that they change something, which is
# why ``MCP_READ_ONLY`` blocks them too: an operator who asks for a read-only server is
# asking for an inert one, and a claim is state.
LOCAL_WRITE_MIN_ROLE: Mapping[ToolName, Role] = MappingProxyType(
    {
        ToolName.CLAIM_WORK_PACKAGE: Role.EXECUTOR,
        ToolName.RELEASE_WORK_PACKAGE: Role.EXECUTOR,
        ToolName.HANDOVER_WORK_PACKAGE: Role.EXECUTOR,
        ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS: Role.EXECUTOR,
    }
)

LOCAL_WRITES: frozenset[ToolName] = frozenset(LOCAL_WRITE_MIN_ROLE)
"""Tools that change this server's own state. Blocked while ``MCP_READ_ONLY`` is true."""

READ_TOOLS: frozenset[ToolName] = frozenset(ToolName) - MUTATIONS - LOCAL_WRITES
"""Tools that never write, to ITFlow or here."""

UNSCOPED_READS: frozenset[ToolName] = frozenset({ToolName.ITFLOW_HEALTH, ToolName.LIST_CATEGORIES})
"""The only tools allowed to answer without naming a scope.

A read is unscoped when **no client's data is involved at all**, not merely when the
scope would be inconvenient to work out. Two qualify: ``itflow_health`` reports on this
server and its link to ITFlow, and ``list_categories`` returns the picker values an
administrator typed into Admin > Lists -- names, kinds and colours, with the per-client
usage counts dropped, because a count of how many records a client has is that client's
data. Everything else declares a scope and is filtered by the runner. The runner treats
an unscoped answer from any other tool as an internal error, so a tool cannot acquire
this by accident.
"""


def _tools_for(role: Role) -> frozenset[ToolName]:
    return READ_TOOLS | frozenset(
        tool
        for tool, minimum in (*MUTATION_MIN_ROLE.items(), *LOCAL_WRITE_MIN_ROLE.items())
        if ROLE_RANK[role] >= ROLE_RANK[minimum]
    )


ROLE_TOOLS: Mapping[Role, frozenset[ToolName]] = MappingProxyType(
    {role: _tools_for(role) for role in Role}
)
"""Tools each role may call (by role alone; scope and allowlists are checked separately)."""


def role_allows(role: Role, tool: ToolName) -> bool:
    """Return True if ``role`` may call ``tool``, ignoring scope and read-only mode."""
    return tool in ROLE_TOOLS[role]


def tools_for_identity(identity: Identity) -> frozenset[ToolName]:
    """The tools an identity may call: its role's set, narrowed by its own lists (I07).

    Three lines, in this order, and the order is the whole point:

    1. start from what the **role** grants, never from the identity's list;
    2. intersect with ``allowed_tools`` when it is set;
    3. subtract ``denied_tools``.

    Starting from the role is what makes widening impossible. A list that names a tool
    the role does not grant cannot add it, because step 1 never put it in the set and
    step 2 can only remove. There is no code path that turns a reader into a writer.
    """
    permitted = ROLE_TOOLS[identity.role]
    if identity.allowed_tools is not None:
        permitted &= identity.allowed_tools
    return permitted - identity.denied_tools


def identity_allows(identity: Identity, tool: ToolName) -> bool:
    """Return True if ``identity`` may call ``tool``, ignoring scope and read-only mode."""
    return tool in tools_for_identity(identity)


@dataclass(frozen=True, slots=True)
class Identity:
    """An authenticated MCP client. Immutable. Never carries a token or its hash.

    Attributes:
        name: Unique identity name.
        role: Role of the identity.
        client_ids: Explicit set of ITFlow client IDs it may touch. ``0`` is internal.
        project_ids: Projects whose entities are allowed, or None.
        ticket_ids: Tickets (and their tasks, approvals and notes) allowed, or None.

    ``project_ids`` and ``ticket_ids`` form a **union** (ARCHITECTURE.md section 6, point 3):
    if both are None there is no further restriction; otherwise an entity is allowed if its
    ticket is in ``ticket_ids`` or its project is in ``project_ids``.

    An identity that names **neither** a project nor a ticket, yet is still restricted
    because it was given an *empty* ``project_ids``, reaches the projects this MCP created,
    if its role is orchestrator or owner. That exception is for identities that name
    nothing; it never widens one that names something. An explicit list is an allowlist and
    means exactly itself, which is what ERR-058 restored. With only ``ticket_ids`` an
    identity does not see whole projects, and now the code agrees with that sentence.
    """

    name: str
    role: Role
    client_ids: frozenset[int]
    project_ids: frozenset[int] | None = None
    ticket_ids: frozenset[int] | None = None
    expires_at: str | None = None
    """ISO-8601 instant after which the bearer token stops working, or None for never.

    ``None`` is deliberately the *schema* default so migration 007 could add the column,
    and it means "never expires". The 90-day default the owner chose is applied where an
    identity is enrolled, not here: a value missing from an old row means never, and
    silently expiring agents that were enrolled before expiry existed would be a
    migration that locks people out.
    """
    allowed_tools: frozenset[ToolName] | None = None
    """Tools this identity may call, or None for "every tool its role allows" (I07).

    This can only ever **narrow**. The effective set is the intersection with what the
    role already grants, so naming a tool the role does not have grants nothing: the
    intersection drops it. That is deliberate and structural rather than a validation
    rule, because a validation rule can be bypassed by a future caller and an
    intersection cannot.
    """
    denied_tools: frozenset[ToolName] = frozenset()
    """Tools this identity may never call, whatever its role or allowlist says (I07).

    Subtracted last, so a denial always wins. The owner's D-62 is exactly this shape:
    an orchestrator that must not close anything is an orchestrator with
    ``resolve_work_package`` and ``complete_task`` denied, not a new role.
    """
    agent_id: str | None = None
    """Opaque, immutable identifier assigned at enrolment (migration 006).

    ``name`` is a label a human chose and may change; this does not, which is what makes
    it usable as the stable agent identity the roadmap asks for. It is ``None`` only for
    an identity that came from a TOML file and was never enrolled through the database,
    and the audit keeps that ``None`` rather than inventing a value.
    """
    allowed_credential_scopes: frozenset[tuple[int, int]] = frozenset()
    """Trusted (client_id, credential_id) metadata grants; an empty set denies all."""


@dataclass(frozen=True, slots=True)
class Scope:
    """Scope of an ITFlow entity, **read from ITFlow**, never taken from agent arguments.

    Attributes:
        client_id: Owning client; ``0`` is internal.
        project_id: Project the entity belongs to, or None if it has none.
        ticket_id: Ticket the entity is, or belongs to, or None (e.g. a project, a document).
    """

    client_id: int
    project_id: int | None = None
    ticket_id: int | None = None
    global_scope: bool = False
    credential_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.global_scope, bool):
            raise ValueError("global_scope must be a boolean.")
        if self.credential_id is not None and (
            isinstance(self.credential_id, bool) or self.credential_id <= 0
        ):
            raise ValueError("credential_id must be a positive integer.")
        if self.global_scope and (
            self.client_id != 0
            or self.project_id is not None
            or self.ticket_id is not None
            or self.credential_id is not None
        ):
            raise ValueError("global scope is reserved for global resources.")


class Verification(StrEnum):
    """Whether the result of a write was confirmed by re-reading ITFlow."""

    VERIFIED = "verified"
    PENDING = "pending"
    NOT_APPLICABLE = "not_applicable"


class ErrorInfo(BaseModel):
    """Error part of a ``ToolResult``."""

    model_config = ConfigDict(frozen=True)

    code: ErrorCode
    message: str
    retryable: bool = False

    @classmethod
    def from_error(cls, error: AppError) -> ErrorInfo:
        """Build the public error info from an ``AppError``."""
        return cls(code=error.code, message=error.message, retryable=error.retryable)


OperationId = Annotated[
    str,
    StringConstraints(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
"""Idempotency key chosen by the agent: 8 to 128 characters."""


MAX_WARNINGS = 10
"""Most warnings the runner keeps in one result."""
MAX_WARNING_LENGTH = 200
"""Longest warning the runner keeps; longer ones are truncated by length only."""


class ToolResult(BaseModel):
    """Response of every tool. ``ok`` and ``error`` are mutually exclusive.

    ``warnings`` are fixed notices written by our code (never an ITFlow text, an argument
    value or a secret): for example a field ITFlow stored differently from what was sent.
    They are allowed in successful and failed results. The runner keeps at most
    ``MAX_WARNINGS`` of at most ``MAX_WARNING_LENGTH`` characters, without repeats and in
    order. It truncates by length only: that a warning carries no content is the
    responsibility of the tool that produces it.
    """

    model_config = ConfigDict(frozen=True)

    ok: bool
    operation_id: str | None = None
    entity_type: str | None = None
    entity_id: int | None = None
    data: dict[str, Any] | None = None
    verification: Verification = Verification.NOT_APPLICABLE
    error: ErrorInfo | None = None
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _ok_xor_error(self) -> ToolResult:
        if self.ok and self.error is not None:
            raise ValueError("a successful result cannot carry an error")
        if not self.ok and self.error is None:
            raise ValueError("a failed result must carry an error")
        return self

    @classmethod
    def failure(
        cls,
        error: AppError,
        operation_id: str | None = None,
        warnings: tuple[str, ...] = (),
    ) -> ToolResult:
        """Build a failed result from an ``AppError``."""
        return cls(
            ok=False,
            operation_id=operation_id,
            error=ErrorInfo.from_error(error),
            warnings=warnings,
        )
