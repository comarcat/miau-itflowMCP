from __future__ import annotations

import logging
from typing import cast

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, Field

from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Identity, Role, ToolName, ToolResult
from miautrix_itflow_mcp.tools import register_tool


class _TestApp:
    def __init__(self, denied=(), audit_available=True):
        self.identities = self
        self.policy = self
        self.runner = self
        self.denied = set(denied)
        self.audit_rows = []
        self.audit_available = audit_available

    def current(self):
        return Identity("test-agent", Role.ORCHESTRATOR, frozenset({0}))

    def authorize_tool(self, _identity, tool):
        if tool in self.denied:
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")

    async def audit_refusal(self, identity, tool, error, started):
        self.audit_rows.append((identity.name if identity else None, tool, error.code))
        return self.audit_available


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1, le=3, description="A bounded count")
    label: str | None = Field(default=None, max_length=8, description="Optional label")


class _MutationInput(_Input):
    operation_id: str


@pytest.mark.anyio
async def test_tool_schema_and_validation_use_argument_model() -> None:
    server = MCPServer(name="test", version="1")
    app = _TestApp()

    async def handler(args: BaseModel) -> ToolResult:
        return ToolResult(ok=True, entity_type="test", data=args.model_dump())

    register_tool(
        server,
        app,
        ToolName.GET_TICKET,
        _Input,
        handler,
        description="Test tool",
        destructive=False,
    )
    register_tool(
        server,
        app,
        ToolName.UPDATE_PROJECT,
        _MutationInput,
        handler,
        description="Test mutation",
        destructive=True,
    )
    with pytest.raises(ValueError, match="already registered"):
        register_tool(
            server,
            app,
            ToolName.GET_TICKET,
            _Input,
            handler,
            description="Duplicate",
            destructive=False,
        )
    with pytest.raises(ValueError, match="unknown tool name"):
        register_tool(
            server,
            app,
            cast(ToolName, "unknown_tool"),
            _Input,
            handler,
            description="Unknown",
            destructive=False,
        )
    async with Client(server) as client:
        listed = await client.list_tools()
        tool = next(item for item in listed.tools if item.name == "get_ticket")
        mutation = next(item for item in listed.tools if item.name == "update_project")
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is True
        assert mutation.annotations.read_only_hint is False
        assert mutation.annotations.destructive_hint is True
        assert mutation.annotations.idempotent_hint is True
        assert tool.input_schema["required"] == ["count"]
        assert tool.input_schema["properties"]["count"]["maximum"] == 3
        assert tool.input_schema["properties"]["label"]["anyOf"][0]["maxLength"] == 8
        assert tool.input_schema["additionalProperties"] is False

        accepted = await client.call_tool("get_ticket", {"count": 2, "label": "ok"})
        assert accepted.structured_content["data"] == {"count": 2, "label": "ok"}

        for invalid in (
            {"count": 4},
            {"count": 2, "label": "too long!"},
            {"count": 2, "secret": "do not echo"},
            {"label": "missing"},
        ):
            result = await client.call_tool("get_ticket", invalid)
            assert result.structured_content["ok"] is False
            assert result.structured_content["error"]["code"] == "invalid_input"
            assert "do not echo" not in str(result.structured_content)


def test_mutations_require_operation_id_and_truthful_destructive_hint() -> None:
    server = MCPServer(name="test", version="1")

    async def handler(args: BaseModel) -> ToolResult:
        return ToolResult(ok=True, entity_type="test", data=args.model_dump())

    with pytest.raises(TypeError, match="operation_id"):
        register_tool(
            server,
            object(),
            ToolName.UPDATE_PROJECT,
            _Input,
            handler,
            description="Mutation missing guard",
            destructive=True,
        )
    with pytest.raises(TypeError, match="destructive"):
        register_tool(
            server,
            object(),
            ToolName.GET_TICKET,
            _Input,
            handler,
            description="Incorrect annotation",
            destructive=True,
        )


@pytest.mark.anyio
async def test_errors_are_safe_and_unexpected_failures_are_logged(caplog) -> None:
    server = MCPServer(name="test", version="1")
    app = _TestApp()

    async def app_error(_args: _Input) -> ToolResult:
        raise AppError(ErrorCode.CONFLICT, "Safe conflict")

    register_tool(
        server,
        app,
        ToolName.GET_TICKET,
        _Input,
        app_error,
        description="Known failure",
        destructive=False,
    )
    async with Client(server) as client:
        result = await client.call_tool("get_ticket", {"count": 1})
    assert result.structured_content["error"]["code"] == "conflict"
    assert app.audit_rows == [("test-agent", ToolName.GET_TICKET, ErrorCode.CONFLICT)]

    server = MCPServer(name="test", version="1")

    async def unexpected(_args: _Input) -> ToolResult:
        raise RuntimeError("secret in repr")

    register_tool(
        server,
        app,
        ToolName.GET_TICKET,
        _Input,
        unexpected,
        description="Unexpected failure",
        destructive=False,
    )
    caplog.set_level(logging.ERROR, logger="miautrix_itflow_mcp.tools")
    async with Client(server) as client:
        result = await client.call_tool("get_ticket", {"count": 1})
    assert result.structured_content["error"]["code"] == "internal"
    assert "get_ticket" in caplog.text and "RuntimeError" in caplog.text
    assert "secret in repr" not in caplog.text
    assert "secret in repr" not in str(result.structured_content)
    assert app.audit_rows == [
        ("test-agent", ToolName.GET_TICKET, ErrorCode.CONFLICT),
        ("test-agent", ToolName.GET_TICKET, ErrorCode.INTERNAL),
    ]


@pytest.mark.anyio
async def test_refusal_order_audits_bad_arguments_and_denies_writes_first() -> None:
    app = _TestApp(denied={ToolName.UPDATE_PROJECT})
    server = MCPServer(name="audit-order", version="1")

    async def handler(args: BaseModel) -> ToolResult:
        return ToolResult(ok=True, data=args.model_dump())

    register_tool(
        server,
        app,
        ToolName.GET_TICKET,
        _Input,
        handler,
        description="Read tool",
        destructive=False,
    )
    register_tool(
        server,
        app,
        ToolName.UPDATE_PROJECT,
        _MutationInput,
        handler,
        description="Write tool",
        destructive=True,
    )
    async with Client(server) as client:
        invalid_read = await client.call_tool("get_ticket", {"secret": "must-not-audit"})
        denied_write = await client.call_tool("update_project", {"secret": "also-secret"})
    assert invalid_read.structured_content["error"]["code"] == "invalid_input"
    assert denied_write.structured_content["error"]["code"] == "forbidden"
    assert app.audit_rows == [
        ("test-agent", ToolName.GET_TICKET, ErrorCode.INVALID_INPUT),
        ("test-agent", ToolName.UPDATE_PROJECT, ErrorCode.FORBIDDEN),
    ]
    assert "secret" not in repr(app.audit_rows)


@pytest.mark.anyio
async def test_refusal_stays_refused_and_reports_audit_failure() -> None:
    app = _TestApp(denied={ToolName.UPDATE_PROJECT}, audit_available=False)
    server = MCPServer(name="audit-failure", version="1")
    handler_calls = 0

    async def handler(args: BaseModel) -> ToolResult:
        nonlocal handler_calls
        handler_calls += 1
        return ToolResult(ok=True, data=args.model_dump())

    register_tool(
        server,
        app,
        ToolName.UPDATE_PROJECT,
        _MutationInput,
        handler,
        description="Write tool",
        destructive=True,
    )
    async with Client(server) as client:
        result = await client.call_tool(
            "update_project", {"count": 1, "operation_id": "denied-audit-failure"}
        )
    assert result.structured_content["ok"] is False
    assert result.structured_content["error"]["code"] == "internal"
    assert "request was refused" in result.structured_content["error"]["message"]
    assert handler_calls == 0
