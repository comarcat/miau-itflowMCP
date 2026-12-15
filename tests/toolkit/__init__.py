"""Reusable integration toolkit for tools.

Usage::

    async with ToolKit(tmp_path, role="executor") as kit:
        kit.fake.seed_ticket(ticket_client_id=17, ticket_number=1)
        result = await kit.call("get_ticket", ticket_id=1)

    # Mutations: describe the tool with MutationCase and call
    # ``await run_mutation_suite(case, kit)`` from tests.toolkit.checks; reads use
    # ReadCase and ``run_read_suite``. Faults support ``nth``, ``times``, ``after`` and
    # ``persistent`` through ``fake.inject_fault``. Inspect ``fake.requests`` and
    # ``fake.customer_events``.

The fixture uses the real HTTP client, database, policy, operation runner, MCP
server, and SDK Client. ``kit.reopen()`` closes and rebuilds the full stack using
the same database path and FakeITFlow. ``loopback=True`` uses the fake's managed
loopback server instead of ASGITransport.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from jsonschema import validate
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp import __version__
from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.compatibility import C15Runner
from miautrix_itflow_mcp.config import load_settings
from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.identity import StdioIdentityProvider
from miautrix_itflow_mcp.models import Role, ToolResult
from miautrix_itflow_mcp.policy import DefaultPolicy
from miautrix_itflow_mcp.runner import OperationRunner
from miautrix_itflow_mcp.server import create_server
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

ROLES = tuple(Role)


@dataclass(frozen=True)
class Refusal:
    """A call the tool must refuse, with the exact code and no POST.

    ``arguments`` are merged over the case arguments; ``seed`` (optional) runs after the
    case seed to build the refusing situation (closed ticket, existing task, ...).
    ``requests=0`` also demands that no request of any kind reaches ITFlow (use it for
    input that must be rejected before anything is read, C-04).
    """

    name: str
    code: ErrorCode
    arguments: dict[str, Any]
    seed: Callable[[FakeITFlow, Any], Any] | None = None
    requests: int | None = None


@dataclass(frozen=True)
class HiddenState:
    """A state that makes the tool refuse, applied to the HIDDEN entity of a scope check.

    The answer for the hidden entity in that state must still equal the one for a missing
    entity, byte for byte (authorise before judging). ``apply(fake, seed)`` changes the
    seeded world (close the ticket, complete the task, add a contact...); ``arguments``
    are merged into both calls (a stale ``expected_updated_at``).
    """

    name: str
    apply: Callable[[FakeITFlow, Any], Any] | None = None
    arguments: dict[str, Any] | None = None


@dataclass(frozen=True)
class MutationCase:
    """Description a feature module supplies to a common mutation check.

    Required: ``tool``, ``arguments`` (valid, with ``operation_id``), ``posts`` (POSTs of
    one normal call), ``seed`` (builds the fake state and returns something for
    ``effect``), ``effect`` (number of effects found: created rows, notes, changes; it must
    be exactly 1 after one successful call) and ``step_endpoints`` (one entry per step, in
    order; ``len`` must equal ``posts``).

    Optional, each switches on more checks (see README):
        reconciliation_supported: False when the tool cannot reconcile by design.
        effect_after_step: effect when only the first ``i`` steps were applied.
        scope_checks: ``(argument, missing_value, hidden_value[, overrides])``; ``seed``
            must also create the hidden entity. ``overrides`` may hold ``scopes``,
            ``allowed_client_ids`` and ``allowed_project_ids`` for cross-client and
            cross-project variants.
        spoof_arguments: extra arguments (for example another ``client_id``) merged into
            the scope checks; scope must still come from ITFlow.
        refusals: calls that must be refused (conflicts, closed tickets, invalid input).
        body_keys: exact key set of each step's POST body.
        client_id: the real client of the entity; every body ``client_id`` must match.
        ref_steps: indexes of creation steps that carry ``MCP-REF`` and reconcile by it.
        coerced_arguments: overrides that ITFlow silently changes; result must be pending.
        satisfied_arguments / unsatisfied_arguments: overrides for a second operation
            after the first one was applied; the first must be ``already_satisfied``
            (no POST), the second must POST ``unsatisfied_posts`` times with
            ``unsatisfied_body_keys``.
        mismatch_arguments: overrides for the same-id-different-payload check.
        hidden_states: refusing states applied to the hidden entity of ``scope_checks[0]``.
        is_update: the tool updates; ``refusals`` must then contain ``no_fields`` and
            ``only_expected_updated_at`` (invalid_input, zero requests) and
            ``satisfied_arguments`` must be set.
        declared_fields: keys allowed inside the result ``data``; undeclared ones fail.
        not_applicable: ``{field_name: reason}`` for each required input below that does
            not apply to this tool. The suite refuses a case that neither supplies
            ``scope_checks``, ``refusals``, ``body_keys``, ``client_id``, ``ref_steps``,
            ``satisfied_arguments`` and ``coerced_arguments`` nor says why not.
        embedded_seed / embedded_scopes / embedded_hidden_strings / embedded_hidden_numbers:
            ``embedded_seed(fake, seed)`` adds, to the target (or its project), items of
            another client; ``embedded_scopes`` limit the identity (for example
            ``{"client_ids": [0], "project_ids": [80]}``). No string or number of
            ``embedded_hidden_*`` (subjects, ids, totals) may appear in the first call, the
            replay, an already-satisfied repeat or the retry after a lost answer.
            Required unless ``not_applicable`` says why the result embeds nothing.
        foreign_arguments: overrides for the "other operation" of the reconcile-foreign
            check when the same arguments would already be satisfied (a second task of the
            same ticket, another ticket...), so that operation B really writes.
        updated_row: ``(fake, seed) -> row`` of the entity the tool updates. Required when
            the tool's input schema has ``expected_updated_at``; the kit then checks the
            right value, a stale value, a lost answer, a hidden entity and a change between
            prepare and precheck, and a case cannot opt out.
        definitive_arguments: kept for compatibility, unused.
    """

    tool: str
    arguments: dict[str, Any]
    posts: int
    seed: Callable[[FakeITFlow], Any]
    effect: Callable[[FakeITFlow, Any], int]
    operation_id: str = "toolkit-operation-0001"
    step_endpoints: tuple[str, ...] = ()
    reconciliation_supported: bool = True
    definitive_arguments: dict[str, Any] | None = None
    effect_after_step: Callable[[FakeITFlow, Any, int], int] | None = None
    kit: Any | None = None
    scope_checks: tuple[tuple[Any, ...], ...] = ()
    spoof_arguments: dict[str, Any] | None = None
    refusals: tuple[Refusal, ...] = ()
    body_keys: tuple[frozenset[str], ...] = ()
    client_id: int | None = None
    ref_steps: tuple[int, ...] = ()
    coerced_arguments: dict[str, Any] | None = None
    satisfied_arguments: dict[str, Any] | None = None
    unsatisfied_arguments: dict[str, Any] | None = None
    unsatisfied_posts: int = 1
    unsatisfied_body_keys: frozenset[str] | None = None
    mismatch_arguments: dict[str, Any] | None = None
    declared_fields: set[str] | None = None
    not_applicable: dict[str, str] = field(default_factory=dict)
    hidden_states: tuple[HiddenState, ...] = ()
    is_update: bool = False
    embedded_seed: Callable[[FakeITFlow, Any], Any] | None = None
    embedded_scopes: dict[str, Any] | None = None
    embedded_hidden_strings: tuple[str, ...] = ()
    embedded_hidden_numbers: tuple[int, ...] = ()
    updated_row: Callable[[FakeITFlow, Any], dict[str, Any]] | None = None
    foreign_arguments: dict[str, Any] | None = None


@dataclass(frozen=True)
class ReadCase:
    """Description used by the read suite for a single or listing tool.

    ``seed_visible`` and ``seed_hidden`` build one row the identity may see and one it
    may not (another client, a project outside the allowlist, ...). ``declared_fields``
    are the keys allowed inside ``data`` (the ``ToolResult`` envelope keys are always
    allowed). ``hidden_arguments`` and ``missing_arguments`` address the hidden and a
    non-existent entity of a single read; ``spoof_arguments`` are extra arguments (such
    as a visible ``client_id``) that must not make a hidden entity readable.
    Embedded data (tickets inside an internal project): ``embedded_seed`` builds a
    container the identity may read holding items of another client, ``embedded_arguments``
    read it, ``embedded_scopes`` limit the identity (for example ``{"client_ids": [0]}``),
    and no string of ``embedded_hidden_strings`` or number of ``embedded_hidden_numbers``
    (subjects, ids, totals) may appear anywhere in the output.
    ``missing_arguments`` is required for single reads; a listing says
    ``not_applicable={"missing_arguments": "listing"}``.
    """

    tool: str
    arguments: dict[str, Any]
    seed_visible: Callable[[FakeITFlow], Any]
    seed_hidden: Callable[[FakeITFlow], Any]
    visible_effect: Callable[[FakeITFlow, Any], Any]
    declared_fields: set[str]
    hidden_arguments: dict[str, Any] | None = None
    privacy_markers: tuple[str, ...] = ()
    missing_arguments: dict[str, Any] | None = None
    kit: Any | None = None
    spoof_arguments: dict[str, Any] | None = None
    not_applicable: dict[str, str] = field(default_factory=dict)
    embedded_seed: Callable[[FakeITFlow], Any] | None = None
    embedded_arguments: dict[str, Any] | None = None
    embedded_scopes: dict[str, Any] | None = None
    embedded_hidden_strings: tuple[str, ...] = ()
    embedded_hidden_numbers: tuple[int, ...] = ()


class ToolKit:
    """Async integration stack, reopenable over its original fake and SQLite file."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        role: Role | str = Role.EXECUTOR,
        scopes: dict[str, Any] | None = None,
        read_only: bool = False,
        loopback: bool = False,
        status_map: dict[str, int] | None = None,
        approver: int | None = None,
        fake: FakeITFlow | None = None,
        allowed_client_ids: tuple[int, ...] | list[int] = (0, 17, 18),
        allowed_project_ids: tuple[int, ...] | list[int] | None = None,
        discover: bool = True,
        decrypt_password: str | None = None,
        credentials_enabled: bool = True,
        allowed_tools: tuple[str, ...] | None = None,
        denied_tools: tuple[str, ...] = (),
        admin_storage: bool = False,
    ) -> None:
        self.tmp_path = tmp_path
        self.role = Role(role)
        self.scopes = scopes or {}
        self.fake = fake or FakeITFlow()
        self.allowed_client_ids = tuple(allowed_client_ids)
        self.allowed_project_ids = (
            None if allowed_project_ids is None else tuple(allowed_project_ids)
        )
        self.read_only = read_only
        self.discover = discover
        self.decrypt_password = (
            decrypt_password
            if decrypt_password is not None
            else self.fake.decrypt_password
            if credentials_enabled
            else None
        )
        self._schemas: dict[str, dict[str, Any]] = {}
        self.use_loopback = loopback
        self.status_map = status_map or {}
        self.approver = approver
        self.allowed_tools = allowed_tools
        self.denied_tools = denied_tools
        self.admin_storage_enabled = admin_storage
        self.admin_storage: AdminStorage | None = None
        self.db_path = tmp_path / "toolkit.sqlite3"
        self._client: Client | None = None
        self._api: HttpxITFlowApi | None = None
        self._database: Database | None = None
        self._loopback_context: Any = None
        self.app: Any = None
        self.server: Any = None
        self.identity_tokens: dict[str, str] = {}
        self.settings: Any = None
        self.register_extra: Callable[[Any], None] | None = None

    async def __aenter__(self) -> ToolKit:
        await self.open()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def _settings(self, base_url: str) -> Any:
        identities_path = self.tmp_path / "identities.toml"
        roles = {
            "reader": Role.READER,
            "executor": Role.EXECUTOR,
            "orchestrator": Role.ORCHESTRATOR,
            "owner": Role.OWNER,
        }
        selected_name = next(
            (name for name, role in roles.items() if role is self.role), "executor"
        )
        chunks: list[str] = []
        self.identity_tokens = {}
        for name, identity_role in roles.items():
            token = secrets.token_hex(24)
            self.identity_tokens[name] = token
            s = self.scopes
            clients = s.get("client_ids", [17, 18])
            projects = s.get("project_ids", [1, 71, 72])
            tickets = s.get("ticket_ids", [1, 701, 702])
            fields = [
                f'name = "{name}"',
                f'role = "{identity_role.value}"',
                f'token_sha256 = "{hashlib.sha256(token.encode()).hexdigest()}"',
                f"client_ids = {json.dumps(clients)}",
            ]
            if name == selected_name and self.allowed_tools is not None:
                fields.append(f"allowed_tools = {json.dumps(self.allowed_tools)}")
            if name == selected_name and self.denied_tools:
                fields.append(f"denied_tools = {json.dumps(self.denied_tools)}")
            if projects is not None:
                fields.append(f"project_ids = {json.dumps(projects)}")
            if tickets is not None:
                fields.append(f"ticket_ids = {json.dumps(tickets)}")
            chunks.append("[[identity]]\n" + "\n".join(fields))
        identities_path.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
        env = {
            "ITFLOW_BASE_URL": base_url,
            "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
            "ITFLOW_API_KEY": self.fake.api_key,
            "MCP_ALLOWED_CLIENT_IDS": ",".join(map(str, self.allowed_client_ids)),
            "MCP_DB_PATH": str(self.db_path),
            "MCP_IDENTITIES_FILE": str(identities_path),
            "MCP_READ_ONLY": str(self.read_only).lower(),
            "MCP_TRANSPORT": "stdio",
            "MCP_STDIO_IDENTITY": selected_name,
        }
        if self.decrypt_password is not None:
            env["ITFLOW_DECRYPT_PASSWORD"] = self.decrypt_password
        if self.allowed_project_ids is not None:
            env["MCP_ALLOWED_PROJECT_IDS"] = ",".join(map(str, self.allowed_project_ids))
        if self.status_map:
            env["ITFLOW_STATUS_MAP"] = ",".join(f"{k}={v}" for k, v in self.status_map.items())
        if self.approver:
            env["ITFLOW_APPROVER_USER_ID"] = str(self.approver)
        return load_settings(env)

    async def open(self) -> None:
        if self._client is not None:
            return
        transport: httpx.AsyncBaseTransport | None = None
        if self.use_loopback:
            self._loopback_context = self.fake.loopback()
            base_url = await self._loopback_context.__aenter__()
        else:
            base_url = "http://127.0.0.1"
            transport = httpx.ASGITransport(app=self.fake.app)
        self.settings = self._settings(base_url)
        self._api = HttpxITFlowApi(
            self.settings,
            decrypt_password=self.settings.itflow_decrypt_password,
            transport=transport,
        )
        self._database = Database(self.db_path)
        await self._database.start()
        self.admin_storage = (
            AdminStorage(self._database, hashlib.sha256(b"fake-only-public-reply-test").digest())
            if self.admin_storage_enabled
            else None
        )
        identity_provider = StdioIdentityProvider(self.settings)
        policy = DefaultPolicy(self.settings, self._database)
        self.operation_runner = OperationRunner(
            identity_provider, policy, self._api, self._database
        )
        # Wrapped exactly as __main__ wires it. The suite used a bare OperationRunner
        # while production always ran through C15Runner, so a method the wrapper was
        # missing could not be caught here (ERR-051). The fixture now exercises the
        # wiring that actually ships.
        runner = C15Runner(self.operation_runner, self._api)
        # Pay the compatibility probes here, as a long-running server already has: they
        # happen once per process, not once per operation. Warming them keeps every
        # assertion about "which requests did this operation make" true, while the
        # fixture still runs the wrapper production uses. The probes themselves are
        # covered in tests/server/test_compatibility.py.
        probed_from = len(self.fake.requests)
        await runner._check_support()
        # Drop only the entries the warm-up just added. Clearing the whole log would
        # erase history that checks like restart_between_attempts measure *across* a
        # reopen, which is how the first attempt at this broke nine tests.
        del self.fake.requests[probed_from:]
        from miautrix_itflow_mcp.ports import AppContext

        self.app = AppContext(
            self.settings,
            self._api,
            policy,
            runner,
            identity_provider,
            admin_storage=self.admin_storage,
            database=self._database,
        )
        if self.discover:
            self.server = create_server(self.app)
        else:
            self.server = MCPServer(name="toolkit-test-server", version=__version__)
        if self.register_extra is not None:
            self.register_extra(self)
        self._client = Client(self.server)
        await self._client.__aenter__()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.__aexit__(None, None, None)
            self._client = None
        if self._api is not None:
            await self._api.aclose()
            self._api = None
        if self._database is not None:
            await self._database.close()
            self._database = None
        self.admin_storage = None
        if self._loopback_context is not None:
            await self._loopback_context.__aexit__(None, None, None)
            self._loopback_context = None
        self.app = self.server = None
        self._schemas = {}

    @asynccontextmanager
    async def override(self, **changes: Any) -> AsyncIterator[ToolKit]:
        """Reopen with changed settings (``role``, ``read_only``, ``scopes``,
        ``allowed_client_ids``, ``allowed_project_ids``, ``status_map``, ``approver``)
        and restore everything on exit, even when the body raises."""
        names = (
            "role",
            "read_only",
            "scopes",
            "allowed_client_ids",
            "allowed_project_ids",
            "status_map",
            "approver",
            "allowed_tools",
            "denied_tools",
            "admin_storage_enabled",
        )
        unknown = set(changes) - set(names)
        if unknown:
            raise TypeError(f"unknown ToolKit settings: {sorted(unknown)}")
        saved = {name: getattr(self, name) for name in names}
        try:
            for name, value in changes.items():
                setattr(self, name, Role(value) if name == "role" else value)
            await self.reopen()
            yield self
        finally:
            for name, value in saved.items():
                setattr(self, name, value)
            await self.reopen()

    def mark_project_created(self, project_id: int) -> None:
        """Record ``project_id`` as created by this MCP (ARCHITECTURE.md section 6).

        A shortcut for tests of scope rules; a real ``create_project`` run through the
        runner records the project itself."""
        if self._database is None:
            raise RuntimeError("ToolKit is closed")
        self._database._projects.add(int(project_id))

    async def reopen(self) -> None:
        await self.close()
        await self.open()

    async def call(self, tool: str, **arguments: Any) -> ToolResult:
        """Call ``tool`` through the MCP client; validate the published output schema."""
        if self._client is None:
            raise RuntimeError("ToolKit is closed")
        raw = await self._client.call_tool(tool, arguments)
        if raw.structured_content is None:
            raise AssertionError(f"{tool} did not return structured ToolResult content")
        result = ToolResult.model_validate(raw.structured_content)
        validate(instance=raw.structured_content, schema=await self.published_output_schema(tool))
        return result

    async def published_tool(self, tool: str) -> Any:
        """The ``tools/list`` entry of ``tool`` (input schema and annotations)."""
        if self._client is None:
            raise RuntimeError("ToolKit is closed")
        for item in (await self._client.list_tools()).tools:
            if item.name == tool:
                return item
        raise AssertionError(f"tools/list does not publish {tool}")

    async def published_output_schema(self, tool: str) -> dict[str, Any]:
        if self._client is None:
            raise RuntimeError("ToolKit is closed")
        if tool not in self._schemas:
            listed = await self._client.list_tools()
            for item in listed.tools:
                if item.output_schema is not None:
                    self._schemas[item.name] = item.output_schema
        if tool not in self._schemas:
            raise AssertionError(f"tools/list did not publish an output schema for {tool}")
        return self._schemas[tool]


__all__ = ["ROLES", "HiddenState", "MutationCase", "ReadCase", "Refusal", "ToolKit"]
