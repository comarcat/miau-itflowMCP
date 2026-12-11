"""Reusable integration toolkit for tools.

Usage::

    async with ToolKit(tmp_path, role="executor") as kit:
        kit.fake.seed_ticket(ticket_client_id=17, ticket_number=1)
        result = await kit.call("get_ticket", ticket_id=1)

    # For mutations, use ``kit.mutation_case(...)`` with a seed/effect pair and the
    # assertion helpers below. Faults support ``nth``, ``times``, ``after`` and
    # ``persistent`` through ``fake.inject_fault``. Inspect ``fake.requests`` and
    # ``fake.customer_events``; ``fake.assert_no_customer_contact()`` checks all
    # contact types, including public replies on tickets without contacts.

The fixture uses the real HTTP client, database, policy, operation runner, MCP
server, and SDK Client. ``kit.reopen()`` closes and rebuilds the full stack using
the same database path and FakeITFlow. ``loopback=True`` uses the fake's managed
loopback server instead of ASGITransport.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from jsonschema import validate
from mcp.client import Client
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp.client import HttpxITFlowApi
from miautrix_itflow_mcp.config import load_settings
from miautrix_itflow_mcp.identity import StdioIdentityProvider
from miautrix_itflow_mcp.models import Role, ToolResult
from miautrix_itflow_mcp.policy import DefaultPolicy
from miautrix_itflow_mcp.runner import OperationRunner
from miautrix_itflow_mcp.server import create_server
from miautrix_itflow_mcp.storage import Database

ROLES = tuple(Role)


@dataclass(frozen=True)
class MutationCase:
    """Description a feature module supplies to a common mutation check."""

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
    scope_checks: tuple[tuple[str, Any, Any], ...] = ()


@dataclass(frozen=True)
class ReadCase:
    """Description used by the read suite for a single or listing tool."""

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
    ) -> None:
        self.tmp_path = tmp_path
        self.role = Role(role)
        self.scopes = scopes or {}
        self.allowed_client_ids = tuple(allowed_client_ids)
        self.allowed_project_ids = (
            None if allowed_project_ids is None else tuple(allowed_project_ids)
        )
        self.read_only = read_only
        self.use_loopback = loopback
        self.status_map = status_map or {}
        self.approver = approver
        self.fake = fake or FakeITFlow()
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
            if projects is not None:
                fields.append(f"project_ids = {json.dumps(projects)}")
            if tickets is not None:
                fields.append(f"ticket_ids = {json.dumps(tickets)}")
            chunks.append("[[identity]]\n" + "\n".join(fields))
        identities_path.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
        env = {
            "ITFLOW_BASE_URL": base_url,
            "ITFLOW_API_KEY": self.fake.api_key,
            "MCP_ALLOWED_CLIENT_IDS": ",".join(map(str, self.allowed_client_ids)),
            "MCP_DB_PATH": str(self.db_path),
            "MCP_IDENTITIES_FILE": str(identities_path),
            "MCP_READ_ONLY": str(self.read_only).lower(),
            "MCP_TRANSPORT": "stdio",
            "MCP_STDIO_IDENTITY": selected_name,
        }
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
        self._api = HttpxITFlowApi(self.settings, transport=transport)
        self._database = Database(self.db_path)
        await self._database.start()
        identity_provider = StdioIdentityProvider(self.settings)
        policy = DefaultPolicy(self.settings, self._database)
        runner = OperationRunner(identity_provider, policy, self._api, self._database)
        from miautrix_itflow_mcp.ports import AppContext

        self.app = AppContext(self.settings, self._api, policy, runner, identity_provider)
        self.server = create_server(self.app)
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
        if self._loopback_context is not None:
            await self._loopback_context.__aexit__(None, None, None)
            self._loopback_context = None
        self.app = self.server = None

    async def reopen(self) -> None:
        await self.close()
        await self.open()

    async def call(self, tool: str, **arguments: Any) -> ToolResult:
        if self._client is None:
            raise RuntimeError("ToolKit is closed")
        raw = await self._client.call_tool(tool, arguments)
        if raw.structured_content is None:
            raise AssertionError(f"{tool} did not return structured ToolResult content")
        result = ToolResult.model_validate(raw.structured_content)
        listed = await self._client.list_tools()
        published = next((item for item in listed.tools if item.name == tool), None)
        if published is None or published.output_schema is None:
            raise AssertionError(f"tools/list did not publish an output schema for {tool}")
        schema = published.output_schema
        validate(instance=result.model_dump(mode="json"), schema=schema)
        return result

    async def published_output_schema(self, tool: str) -> dict[str, Any]:
        if self._client is None:
            raise RuntimeError("ToolKit is closed")
        listed = await self._client.list_tools()
        published = next((item for item in listed.tools if item.name == tool), None)
        if published is None or published.output_schema is None:
            raise AssertionError(f"tools/list did not publish an output schema for {tool}")
        return published.output_schema


def _assert_schema(value: Any, schema: dict[str, Any]) -> None:
    """Validate the ToolResult JSON schema subset without introducing a dependency."""
    if "$ref" in schema:
        ref = schema["$ref"].rsplit("/", 1)[-1]
        _assert_schema(value, ToolResult.model_json_schema()["$defs"][ref])
        return
    expected = schema.get("type")
    if expected == "object":
        assert isinstance(value, dict)
        assert set(schema.get("required", ())) <= value.keys()
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert value.keys() <= props.keys()
        for key, item in value.items():
            if key in props:
                _assert_schema(item, props[key])
    elif expected == "array":
        assert isinstance(value, list)
        for item in value:
            _assert_schema(item, schema["items"])
    elif expected == "string":
        assert isinstance(value, str)
    elif expected == "integer":
        assert isinstance(value, int) and not isinstance(value, bool)
    elif expected == "boolean":
        assert isinstance(value, bool)
    elif expected == "number":
        assert isinstance(value, int | float)
    elif expected == "null":
        assert value is None
    for option in schema.get("anyOf", []):
        try:
            _assert_schema(value, option)
            break
        except AssertionError:
            continue
    else:
        if schema.get("anyOf"):
            raise AssertionError("value does not satisfy anyOf schema")


__all__ = ["ROLES", "MutationCase", "ReadCase", "ToolKit"]
