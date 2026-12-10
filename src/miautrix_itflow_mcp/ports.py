"""Ports (protocols) and the data carried between modules (frozen contract).

Dependency direction: tools -> ports; ``client``, ``policy``, ``runner`` and ``identity``
implement these protocols; ``server`` wires them into an ``AppContext``. Tools never
import an implementation.

How a mutating tool works (ARCHITECTURE.md sections 2 and 5):

1. The tool validates its arguments and calls ``app.runner.mutate(tool, operation_id,
   payload, prepare)``. ``payload`` is the validated tool arguments as a JSON-compatible
   mapping; the runner hashes it (with the tool name) to detect operation mismatch.
2. The runner authenticates, calls ``policy.authorize_tool``, then awaits ``prepare``.
3. ``prepare`` reads ITFlow (through ``app.api``), builds a ``Plan`` carrying the scope
   **read from ITFlow**, and does **not** write. It may raise ``AppError`` (for example
   ``not_found`` or ``precondition_failed``).
4. The runner calls ``policy.authorize_scope``, reserves the operation, and runs each
   ``Step``: POST, then ``verify`` (re-read).
5. The runner turns the result into a ``ToolResult`` and audits it.

Error mapping inside the runner: ``prepare`` raising ``AppError`` gives a failed
``ToolResult`` with that code and no reservation. A ``Step`` whose ``api.write`` raises
``UpstreamRejected`` or ``UpstreamUncertain`` is classified as in ARCHITECTURE.md
section 5. If ``verify`` raises any ``AppError`` after a successful POST, the step counts
as written and the result carries ``verification="pending"``; the POST is never repeated.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings
from .endpoints import ReadEndpoint, WriteEndpoint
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
            only fields declared in ``entities.py``.
    """

    entity_id: int
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ReadOutcome:
    """Result of a read, before the runner turns it into a ``ToolResult``.

    Attributes:
        entity_type: Name such as ``"ticket"`` or ``"project_list"``.
        entity_id: ID of the single entity read, or None for a list or a summary.
        data: JSON-compatible payload; for lists use ``{"items": [...]}``.
        scope: Scope read from ITFlow for a single entity, which the runner authorises
            with ``policy.authorize_scope``. None means the tool already filtered every
            item with ``policy.allows`` (lists, health) and no further check is made.
    """

    entity_type: str
    entity_id: int | None
    data: dict[str, Any]
    scope: Scope | None = None


@dataclass(frozen=True, slots=True)
class Step:
    """One POST of a mutation, with the means to confirm it and to find it again.

    Attributes:
        name: Stable step name stored with the operation (for example ``"evidence_note"``).
        endpoint: Endpoint to POST to.
        body: JSON body. It must already contain the real ``client_id`` read from ITFlow
            and the ``MCP-REF`` reference where the endpoint has a field for it.
        verify: Called once after a successful POST. Re-reads ITFlow and returns the
            entity as it is now. Raises ``AppError`` if it cannot confirm (the runner
            then reports ``verification="pending"``).
        reconcile: Called when a previous attempt ended in ``unknown``. Only reads. Returns
            the entity if the write is found (by ``MCP-REF``, or for tasks by exact name),
            None if it is not there. Raises ``AppError`` (for example ``conflict`` on
            several matches) to send the operation to human review.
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
            Empty if and only if ``already_satisfied`` is set.
        already_satisfied: If the change is already applied, the entity as it is; the
            runner then makes no POST and reports ``verification="not_applicable"``.
    """

    entity_type: str
    scope: Scope
    steps: Sequence[Step]
    already_satisfied: VerifiedEntity | None = None


class ITFlowApi(Protocol):
    """Typed access to the ITFlow API. Implemented by ``client.HttpxITFlowApi``.

    Only members of the endpoint enums can be called. The key travels in the
    ``X-API-Key`` header and never appears in errors, logs or ``repr``.
    """

    async def read(
        self, endpoint: ReadEndpoint, params: Mapping[str, int | str] | None = None
    ) -> list[dict[str, Any]]:
        """GET one page. Returns ``[]`` when ITFlow answers "no results".

        Raises:
            AppError: ``upstream_unavailable`` (retryable) or ``upstream_rejected``.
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
            UpstreamRejected: ITFlow certainly did not write.
            UpstreamUncertain: ITFlow may have written.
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
    """Authorisation. Every denial of an out-of-scope entity is ``not_found``."""

    def authorize_tool(self, identity: Identity, tool: ToolName) -> None:
        """Check role and read-only mode.

        Raises:
            AppError: ``forbidden`` if the role cannot call ``tool`` or the server is
                read-only and ``tool`` mutates.
        """
        ...

    def authorize_scope(self, identity: Identity, tool: ToolName, scope: Scope) -> None:
        """Check the real scope against global and identity allowlists.

        Raises:
            AppError: ``not_found`` if out of scope (indistinguishable from missing).
        """
        ...

    def allows(self, identity: Identity, scope: Scope) -> bool:
        """Return True if the identity may see an entity of ``scope`` (to filter lists)."""
        ...


class Runner(Protocol):
    """Executes tools through the common pipeline. Never raises for expected failures."""

    async def read(
        self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]
    ) -> ToolResult:
        """Authenticate, authorise the tool, run ``call``, authorise ``outcome.scope`` if set.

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

        ``prepare`` receives the identity and ``ref``, the ``MCP-REF`` string to write into
        ITFlow (``text.operation_ref(identity, operation_id)``).
        """
        ...


@dataclass(frozen=True, slots=True)
class AppContext:
    """Everything a tools module receives in ``register(mcp, app)``."""

    settings: Settings
    api: ITFlowApi
    policy: Policy
    runner: Runner
    identities: IdentityProvider
