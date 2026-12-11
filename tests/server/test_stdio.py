from __future__ import annotations

import hashlib
import sys
import textwrap
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from miautrix_itflow_mcp.models import ToolName

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.anyio
async def test_stdio_subprocess_lists_and_calls_health_tool(tmp_path: Path) -> None:
    import os

    temp_dir = tmp_path
    marker = temp_dir / "context-exited"
    identities = temp_dir / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(b'fake-token').hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    script = textwrap.dedent(
        f"""
        from pathlib import Path
        from types import SimpleNamespace
        import miautrix_itflow_mcp.__main__ as entry
        from miautrix_itflow_mcp.models import Identity, Role, ToolResult
        class Api:
            async def read(self, endpoint, params=None):
                return []
        class Runner:
            async def read(self, tool, call):
                return ToolResult(ok=True, entity_type="health", data={{"transport": "stdio"}})
            async def audit_refusal(self, *args): pass
        class Identities:
            def current(self): return Identity('reader', Role.READER, frozenset({{0}}))
        class Policy:
            def authorize_tool(self, identity, tool): pass
        class Context:
            def __init__(self, settings): self.settings = settings
            async def __aenter__(self):
                return SimpleNamespace(settings=self.settings, api=Api(), runner=Runner(),
                                       identities=Identities(), policy=Policy())
            async def __aexit__(self, *args): Path({str(marker)!r}).write_text('closed')
        entry._build_context = lambda settings: Context(settings)
        raise SystemExit(entry.main())
        """
    )
    env = os.environ.copy()
    env.update(
        {
            "ITFLOW_BASE_URL": "https://itflow.example.invalid",
            "ITFLOW_API_KEY": "fake-example-key",
            "MCP_IDENTITIES_FILE": str(identities),
            "MCP_STDIO_IDENTITY": "reader",
            "MCP_ALLOWED_CLIENT_IDS": "0",
            "MCP_DB_PATH": str(temp_dir / "operations.sqlite3"),
            "MCP_TRANSPORT": "stdio",
        }
    )
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", script],
        cwd=PROJECT_ROOT,
        env=env,
    )
    async with Client(params) as client:
        listed = await client.list_tools()
        names = [tool.name for tool in listed.tools]
        assert "itflow_health" in names
        assert len(names) == len(set(names))
        assert set(names) <= {tool.value for tool in ToolName}
        result = await client.call_tool("itflow_health", {})
        assert result.structured_content["ok"] is True
        assert result.structured_content["data"]["transport"] == "stdio"
    assert marker.read_text(encoding="utf-8") == "closed"
