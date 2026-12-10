from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from mcp.client import Client

from miautrix_itflow_mcp.endpoints import ReadEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Identity, Role, ToolName, ToolResult
from miautrix_itflow_mcp.ports import AppContext
from miautrix_itflow_mcp.server import create_server


class _Api:
    def __init__(self) -> None:
        self.calls: list[tuple[ReadEndpoint, dict[str, int | str]]] = []

    async def read(self, endpoint: ReadEndpoint, params=None):
        normalized = dict(params or {})
        self.calls.append((endpoint, normalized))
        if endpoint is ReadEndpoint.PROJECTS:
            raise AppError(ErrorCode.UNSUPPORTED, "Not available.")
        if endpoint is ReadEndpoint.TASKS:
            denied = cast(ErrorCode, SimpleNamespace(value="upstream_denied"))
            raise AppError(denied, "Fake upstream detail must not escape.")
        if endpoint is ReadEndpoint.TICKET_REPLIES:
            raise AppError(ErrorCode.UPSTREAM_REJECTED, "Fake upstream detail must not escape.")
        return []


class _Runner:
    async def read(self, tool: ToolName, call):
        identity = Identity("health-client", Role.READER, frozenset({0}))
        outcome = await call(identity)
        return ToolResult(ok=True, entity_type=outcome.entity_type, data=outcome.data)


def _app(api: _Api) -> AppContext:
    settings = SimpleNamespace(transport="stdio", read_only=True)
    return cast(AppContext, SimpleNamespace(settings=settings, api=api, runner=_Runner()))


@pytest.mark.anyio
async def test_health_uses_valid_read_probes_and_reports_missing_endpoint() -> None:
    api = _Api()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})

    payload = result.structured_content
    assert payload is not None
    assert payload["ok"] is True
    assert payload["data"]["itflow_available"] is True
    assert payload["data"]["read_endpoints"]["projects/read.php"] == "missing"
    assert payload["data"]["read_endpoints"]["tasks/read.php"] == "denied"
    assert payload["data"]["read_endpoints"]["ticket_replies/read.php"] == "unavailable"
    assert payload["data"]["read_endpoints"]["clients/read.php"] == "available"
    assert (ReadEndpoint.TASKS, {"task_id": 1}) in api.calls
    assert (ReadEndpoint.TICKET_REPLIES, {"ticket_id": 1, "limit": 1}) in api.calls
    assert all(not endpoint.value.endswith("create.php") for endpoint, _ in api.calls)
    assert "Fake upstream detail" not in str(payload)
