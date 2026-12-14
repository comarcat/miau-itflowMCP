"""Ports (protocols) and the data carried between modules (frozen contract).

Dependency direction: tools -> ports; ``client``, ``policy``, ``runner`` and ``identity``
implement these protocols; ``server`` wires them into an ``AppContext``. Tools never
import an implementation.

How a mutating tool works (ARCHITECTURE.md sections 2 and 5):

1. The tool validates its arguments and calls ``app.runner.mutate(tool, operation_id,
   payload, prepare)``. ``payload`` is the validated tool arguments as a JSON-compatible
   mapping; the runner hashes it (with the tool name) to detect operation mismatch.
2. The runner authenticates, calls ``policy.authorize_tool`` and looks up the operation
   by ``(identity, operation_id)``. A ``succeeded`` operation is returned without calling
   ``prepare``, authorising the scope stored with it. Only then does it await ``prepare``.
3. ``prepare`` reads ITFlow (through ``app.api``), builds a ``Plan`` carrying the scope
   **read from ITFlow**, and does **not** write. It may raise ``AppError`` (for example
   ``not_found`` or ``precondition_failed``). It must not raise for conditions that the
   write itself makes false (such as "no task with this name exists"): those go in
   ``Plan.precheck``.
4. The runner calls ``policy.authorize_scope``, then ``Plan.precheck`` if there is one and
   no step has been attempted yet, reserves the operation, and runs each ``Step``: POST,
   then ``verify`` (re-read). A step in state ``unknown`` is never sent again, only
   reconciled. From the reservation on, the operation finishes even if the caller
   disconnects.
5. The runner turns the result into a ``ToolResult`` and audits it.

Reads: a tool returns ``ReadOutcome.single``, ``.listing`` or ``.unscoped``; the runner
authorises, filters listing items with ``policy.allows`` and accepts ``unscoped`` only from
``itflow_health``. Tools never call the policy to filter.

Error mapping inside the runner: ``prepare`` or ``precheck`` raising ``AppError`` gives a
failed ``ToolResult`` with that code and no reservation. A ``Step`` whose ``api.write`` raises
``UpstreamRejected`` or ``UpstreamUncertain`` is classified as in ARCHITECTURE.md
section 5. If ``verify`` raises any ``AppError`` after a successful POST, the step counts
as written and the result carries ``verification="pending"`` and a fixed warning; the POST
is never repeated. A ``VerifiedEntity`` with ``verified=False`` gives the same
``pending``, with the warnings of the entity. Warnings of all steps are kept in order
without repeats (at most 10 of at most 200 characters), stored with the step and the
operation, and returned identically on replay.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from .config import Settings
from .endpoints import ReadEndpoint, WriteEndpoint

if TYPE_CHECKING:
    from .runtime import RuntimeSnapshot
    from .storage.admin import AdminStorage
    from .storage.database import Database
from .errors import AppError
from .models import Identity, Scope, ToolName, ToolResult


@dataclass(frozen=True, slots=True)
class WriteResult:
    """Parsed successful response of a POST to ITFlow.

    Attributes:
        insert_id: ``data[0].insert_id`` of a creation, as ``int``; None for updates.
        count: ITFlow's ``count`` as ``int`` (creations send it as a string).
        extra: Any other fields of the response, for internal use. It is never returned
            to an agent, never logged and excluded from ``repr``.
    """

    insert_id: int | None
    count: int
    extra: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class VerifiedEntity:
    """An entity as re-read from ITFlow after a write, ready to return to the agent.

    Attributes:
        entity_id: ID of the entity (``ToolResult.entity_id``).
        data: JSON-compatible dictionary produced by an entity's ``to_data()``; it holds
            only fields declared in ``entities.py`` for everything that comes from ITFlow.
            Envelope keys that our own code creates (``notes``, ``blockers``, ``ready``)
            are allowed too.
        verified: False when the re-read shows that ITFlow stored something other than
            what was sent. ``data`` is then the REAL current data. The write is confirmed
            and never sent again; the runner reports ``verification="pending"``. In
            ``already_satisfied`` nothing was written, so the flag is ignored there.
        warnings: Fixed notices of ours, such as ``"assigned_to: ITFlow stored a
            different value."``: one per differing field, never the content of a value,
            an ITFlow text or a secret. Informative warnings may accompany
            ``verified=True``.
    """

    entity_id: int
    data: dict[str, Any]
    verified: bool = True
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScopedItem:
    """One item of a listing with the scope read from ITFlow for it.

    Attributes:
        scope: Scope of the item (for a ticket child, that of its ticket).
        data: JSON-compatible dictionary from an entity's ``to_data()``.
    """

    scope: Scope
    data: dict[str, Any]


class ReadKind(StrEnum):
    """How a ``ReadOutcome`` declares its scope."""

    SINGLE = "single"
    LISTING = "listing"
    UNSCOPED = "unscoped"


@dataclass(frozen=True, slots=True)
class ReadOutcome:
    """Result of a read. It always declares its scope, in exactly one of three ways.

    Build it only with ``single``, ``listing`` or ``unscoped``. Direct construction in any
    inconsistent state raises ``ValueError``, so a tool cannot forget the scope. The runner
    tells the kinds apart with ``kind``:

    * ``SINGLE``: the runner calls ``policy.authorize_scope(identity, tool, scope)``;
      failure is ``not_found``. ``data`` is returned as is.
    * ``LISTING``: the runner authorises ``parent`` first, if given, then keeps only the
      ``items`` for which ``policy.allows(identity, item.scope)`` is true and returns
      ``{"items": [item.data, ...]}``. Tools never filter listings themselves.
    * ``UNSCOPED``: no entity is involved. The runner accepts it only from the tools in
      ``models.UNSCOPED_READS`` and treats it as an internal error for any other tool.

    Attributes:
        kind: Which of the three forms this is.
        entity_type: Name such as ``"ticket"`` or ``"project_list"``.
        entity_id: ID of the entity for ``SINGLE``; None otherwise.
        data: Payload for ``SINGLE`` and ``UNSCOPED``; must be empty for ``LISTING``.
        scope: Scope for ``SINGLE``; None otherwise.
        items: Scoped items for ``LISTING``; empty otherwise.
        parent: Optional scope of the container of a ``LISTING`` (for example the project
            whose tickets are listed); None otherwise.
        warnings: Optional fixed notices of ours, copied by the runner to the result.
    """

    kind: ReadKind
    entity_type: str
    entity_id: int | None = None
    data: dict[str, Any] = field(default_factory=dict)
    scope: Scope | None = None
    items: tuple[ScopedItem, ...] = ()
    parent: Scope | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.entity_type:
            raise ValueError("entity_type is required")
        if self.kind is ReadKind.SINGLE:
            if self.scope is None or self.entity_id is None or self.items or self.parent:
                raise ValueError("single needs entity_id and scope, and no items or parent")
        elif self.kind is ReadKind.LISTING:
            if self.scope is not None or self.entity_id is not None or self.data:
                raise ValueError("listing carries only items and an optional parent")
        elif (
            self.scope is not None
            or self.entity_id is not None
            or self.items
            or self.parent is not None
        ):
            raise ValueError("unscoped carries only data")

    @classmethod
    def single(
        cls,
        entity_type: str,
        entity_id: int,
        data: dict[str, Any],
        scope: Scope,
        warnings: tuple[str, ...] = (),
    ) -> ReadOutcome:
        """One entity whose real scope was read from ITFlow."""
        return cls(
            ReadKind.SINGLE,
            entity_type,
            entity_id=entity_id,
            data=data,
            scope=scope,
            warnings=warnings,
        )

    @classmethod
    def listing(
        cls,
        entity_type: str,
        items: Sequence[ScopedItem],
        parent: Scope | None = None,
        warnings: tuple[str, ...] = (),
    ) -> ReadOutcome:
        """A list; the runner filters each item with ``policy.allows``."""
        return cls(
            ReadKind.LISTING, entity_type, items=tuple(items), parent=parent, warnings=warnings
        )

    @classmethod
    def unscoped(
        cls, entity_type: str, data: dict[str, Any], warnings: tuple[str, ...] = ()
    ) -> ReadOutcome:
        """Data about no entity. Accepted only from ``itflow_health``."""
        return cls(ReadKind.UNSCOPED, entity_type, data=data, warnings=warnings)


@dataclass(frozen=True, slots=True)
class Step:
    """One POST of a mutation, with the means to confirm it and to find it again.

    Attributes:
        name: Stable step name stored with the operation (for example ``"evidence_note"``).
        endpoint: Endpoint to POST to.
        body: JSON body. It must already contain the real ``client_id`` read from ITFlow
            and the ``MCP-REF`` reference where the endpoint has a field for it.
        verify: Called once after a successful POST. Re-reads ITFlow and returns the
            entity as it is now. If every field sent is as asked it returns
            ``verified=True``. If some field differs it returns the REAL current data with
            ``verified=False`` and one fixed warning per field (never a value). It raises
            only if it cannot read or find the entity; the runner then reports
            ``verification="pending"`` with a fixed warning. Either way the POST is never
            repeated.
        reconcile: Called when a previous attempt ended in ``unknown``; a step in that state
            is never POSTed again, only reconciled. Only reads. Returns
            the entity if the write is found (by ``MCP-REF``, or for tasks by exact name),
            None if it is not there, in which case the operation stays ``unknown``. An
            entity with ``verified=False`` is a confirmed write whose verification is
            pending. Raises
            ``AppError`` (for example ``conflict`` on several matches) to send the
            operation to human review; it also stays ``unknown``.
    """

    name: str
    endpoint: WriteEndpoint
    body: Mapping[str, Any]
    verify: Callable[[WriteResult], Awaitable[VerifiedEntity]]
    reconcile: Callable[[], Awaitable[VerifiedEntity | None]]


@dataclass(frozen=True, slots=True)
class Plan:
    """What ``prepare`` returns: the target scope and the steps to run, in order.

    Attributes:
        entity_type: Name of the entity the tool produces, such as ``"ticket"``.
        scope: Scope of the target, read from ITFlow (never from tool arguments). For a
            creation it is the scope of the new entity (client and parent project/ticket).
        steps: Steps to run in order. The result of the last one is the tool's result.
            Empty if and only if ``already_satisfied`` is set. Step names are unique.
        already_satisfied: If the change is already applied, the entity as it is; the
            runner then makes no POST and reports ``verification="not_applicable"``.
        precheck: Conditions that stop holding because of the write itself, such as "no
            task with this name exists" (``create_task`` raises ``conflict`` here). It
            raises ``AppError`` to refuse. The runner calls it after ``authorize_scope``
            and only if no step has been attempted yet, so an uncertain operation can be
            reconciled instead of failing on its own write. ``prepare`` must not raise
            such conditions.

    Raises:
        ValueError: If ``steps`` is empty without ``already_satisfied`` (or the reverse),
            or two steps share a name.
    """

    entity_type: str
    scope: Scope
    steps: Sequence[Step]
    already_satisfied: VerifiedEntity | None = None
    precheck: Callable[[], Awaitable[None]] | None = None

    def __post_init__(self) -> None:
        if bool(self.steps) == (self.already_satisfied is not None):
            raise ValueError("steps is empty if and only if already_satisfied is set")
        names = [step.name for step in self.steps]
        if len(set(names)) != len(names):
            raise ValueError("step names must be unique")


class ITFlowApi(Protocol):
    """Typed access to the ITFlow API. Implemented by ``client.HttpxITFlowApi``.

    Only members of the endpoint enums can be called. The runtime implementation selects
    the client for the authenticated identity and pinned generation. The key travels in the
    ``X-API-Key`` header and the optional credentials decrypt password in credential request
    bodies; both are supplied by the client, never by a caller, and never appear in errors,
    logs or ``repr``.
    """

    async def read(
        self, endpoint: ReadEndpoint, params: Mapping[str, int | str] | None = None
    ) -> list[dict[str, Any]]:
        """GET one page. Returns ``[]`` when ITFlow answers "no results".

        Raises:
            AppError: ``upstream_unavailable`` (retryable: connection failure, 3xx, 5xx,
                unreadable response), ``rate_limited`` (retryable), ``upstream_rejected``
                (400/405), ``upstream_denied`` (401/403) or ``unsupported`` (404, the
                endpoint does not exist in that ITFlow). Each call has an overall deadline.
        """
        ...

    async def read_all(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str] | None = None,
        *,
        max_items: int = 1000,
    ) -> list[dict[str, Any]]:
        """GET every page. Exceeding ``max_items`` raises ``AppError`` (``precondition_failed``),
        never a silent truncation.
        """
        ...

    async def write(self, endpoint: WriteEndpoint, body: Mapping[str, Any]) -> WriteResult:
        """POST once. Never retried.

        Raises:
            UpstreamRejected: ITFlow certainly did not write. Code ``upstream_rejected``
                (400, 405, explicit ``success: "False"``), ``upstream_denied`` (401, 403),
                ``unsupported`` (404) or ``rate_limited`` (429, retryable); a connection
                failure is retryable.
            UpstreamUncertain: ITFlow may have written (any other outcome).
        """
        ...


class IdentityProvider(Protocol):
    """Gives the identity of the caller of the current tool invocation."""

    def current(self) -> Identity:
        """Return the identity of the current request.

        Raises:
            AppError: ``unauthenticated`` if there is none.
        """
        ...


class ProjectRegistry(Protocol):
    """Which projects this MCP itself created (ARCHITECTURE.md section 6, rule 2).

    Implemented by the storage layer. Recording a creation is the runner's job, once a
    ``projects/create.php`` step succeeds; tools and policy only ask.
    """

    def is_created_by_mcp(self, project_id: int) -> bool:
        """Return True if the MCP created project ``project_id``."""
        ...


class Policy(Protocol):
    """Authorisation. Every denial of an out-of-scope entity is ``not_found``.

    The algorithm is ARCHITECTURE.md section 6: role, then points 1 to 4 (client allowlists,
    project restriction by entity kind, identity restriction as a union of ``ticket_ids``,
    ``project_ids`` and "created by this MCP" for orchestrator/owner), then read-only mode.
    """

    def authorize_tool(self, identity: Identity, tool: ToolName) -> None:
        """Check role and read-only mode.

        Raises:
            AppError: ``forbidden`` if the role cannot call ``tool`` or the server is
                read-only and ``tool`` mutates.
        """
        ...

    def authorize_scope(self, identity: Identity, tool: ToolName, scope: Scope) -> None:
        """Check the real scope with the section 6 algorithm (points 1 to 3).

        Raises:
            AppError: ``not_found`` if out of scope (indistinguishable from missing).
        """
        ...

    def allows(self, identity: Identity, scope: Scope) -> bool:
        """Return True if the identity may see ``scope``: the section 6 algorithm, points 1
        to 3, without the tool or read-only checks. Used by the runner to filter listings.
        """
        ...


class Runner(Protocol):
    """Executes tools through the common pipeline. Never raises for expected failures."""

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        """Authenticate, authorise the tool, run ``call``, then apply the outcome's scope.

        By ``outcome.kind``: ``SINGLE`` is authorised with ``authorize_scope``; ``LISTING``
        authorises ``parent`` if given and keeps only items passing ``policy.allows``;
        ``UNSCOPED`` is accepted only for the tools in ``models.UNSCOPED_READS``.

        ``AppError`` raised by ``call`` becomes a failed ``ToolResult``; any other
        exception becomes ``internal`` without detail.
        """
        ...

    async def mutate(
        self,
        tool: ToolName,
        operation_id: str,
        payload: Mapping[str, Any],
        prepare: Callable[[Identity, str], Awaitable[Plan]],
    ) -> ToolResult:
        """Run a mutation with reservation, POST, verification and audit.

        Order: identity, tool permission, operation lookup, ``prepare``, scope permission,
        ``Plan.precheck`` (only when no step was attempted), reservation, POST. A stored
        ``succeeded`` result skips ``prepare``. A step in state ``unknown`` is reconciled,
        never sent again. Once reserved, the operation finishes even if the caller
        disconnects.

        ``prepare`` receives the identity and ``ref``, the ``MCP-REF`` string to write into
        ITFlow (``text.operation_ref(identity, operation_id)``).
        """
        ...

    async def audit_refusal(
        self, identity: Identity | None, tool: ToolName, error: AppError, started: float
    ) -> bool:
        """Record an attempt refused before the pipeline ran; return whether it was stored.

        The tool wrapper calls this for every refusal it decides itself: an unknown
        identity, a tool the role may not call, a mutation while read-only, invalid
        arguments, and any unexpected exception. A denied attempt is the part of the
        audit trail that matters most, so this is part of the protocol and **every**
        implementation must provide it, wrappers included: a wrapper that forgets it
        turns each refusal into an opaque error with no audit row (ERR-051).
        """
        ...


@dataclass(frozen=True, slots=True)
class AppContext:
    """Core tool context plus the optional administration store used by the HTTP panel."""

    settings: Settings
    api: ITFlowApi
    policy: Policy
    runner: Runner
    identities: IdentityProvider
    runtime: RuntimeSnapshot | None = None
    admin_storage: AdminStorage | None = None
    # The operations store, needed by the tools that change this server's own state
    # rather than ITFlow's (1.11, work claims). Optional for the same reason
    # ``admin_storage`` is: a context assembled for a narrow test need not carry it, and
    # a tool that needs it says so instead of assuming.
    database: Database | None = None


def current_settings(app: AppContext) -> Settings:
    """Return settings from the request-pinned generation when runtime reload is enabled."""
    runtime = getattr(app, "runtime", None)
    return runtime.current() if runtime is not None else app.settings
