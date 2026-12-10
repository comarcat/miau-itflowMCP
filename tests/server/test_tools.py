from __future__ import annotations

import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, Field

from miautrix_itflow_mcp.models import ToolName, ToolResult
from miautrix_itflow_mcp.tools import register_tool


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1, le=3, description="A bounded count")
    label: str | None = Field(default=None, max_length=8, description="Optional label")


class _MutationInput(_Input):
    operation_id: str


@pytest.mark.anyio
async def test_tool_schema_and_validation_use_argument_model() -> None:
    server = MCPServer(name="test", version="1")

    async def handler(args: BaseModel) -> ToolResult:
        return ToolResult(ok=True, entity_type="test", data=args.model_dump())

    register_tool(
        server,
        object(),  # type: ignore[arg-type]
        ToolName.GET_TICKET,
        _Input,
        handler,
        description="Test tool",
    )
    register_tool(
        server,
        object(),  # type: ignore[arg-type]
        ToolName.UPDATE_PROJECT,
        _MutationInput,
        handler,
        description="Test mutation",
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
