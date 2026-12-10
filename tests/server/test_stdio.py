from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.anyio
async def test_stdio_subprocess_lists_and_calls_health_tool() -> None:
    script = textwrap.dedent(
        """
        import asyncio
        from types import SimpleNamespace
        from miautrix_itflow_mcp.models import Identity, Role, ToolResult
        from miautrix_itflow_mcp.server import create_server

        class Api:
            async def read(self, endpoint, params=None):
                return []

        class Runner:
            async def read(self, tool, call):
                identity = Identity("stdio-test", Role.READER, frozenset({0}))
                outcome = await call(identity)
                return ToolResult(ok=True, entity_type=outcome.entity_type, data=outcome.data)

        settings = SimpleNamespace(transport="stdio", read_only=True)
        app = SimpleNamespace(settings=settings, api=Api(), runner=Runner())
        asyncio.run(create_server(app).run_stdio_async())
        """
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", script],
        cwd=PROJECT_ROOT,
    )
    async with Client(params) as client:
        listed = await client.list_tools()
        assert [tool.name for tool in listed.tools] == ["itflow_health"]
        result = await client.call_tool("itflow_health", {})
        assert result.structured_content["ok"] is True
        assert result.structured_content["data"]["transport"] == "stdio"
