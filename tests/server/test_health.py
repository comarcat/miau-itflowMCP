from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast

import pytest
from mcp.client import Client

import miautrix_itflow_mcp.tools.health as health_module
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
            raise AppError(ErrorCode.UPSTREAM_DENIED, "Fake upstream detail must not escape.")
        if endpoint is ReadEndpoint.TICKET_REPLIES:
            raise AppError(ErrorCode.UPSTREAM_REJECTED, "Fake upstream detail must not escape.")
        return []


class _Runner:
    async def read(self, tool: ToolName, call):
        identity = Identity("health-client", Role.READER, frozenset({0}))
        outcome = await call(identity)
        return ToolResult(ok=True, entity_type=outcome.entity_type, data=outcome.data)


def _app(api: _Api, *, read_only: bool = True) -> AppContext:
    settings = SimpleNamespace(transport="stdio", read_only=read_only)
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


@pytest.mark.anyio
async def test_health_reports_configured_read_only_mode() -> None:
    server = create_server(_app(_Api(), read_only=False))
    assert "untrusted data" in server.instructions
    async with Client(server) as client:
        result = await client.call_tool("itflow_health", {})
    assert result.structured_content["data"]["read_only"] is False


@pytest.mark.anyio
async def test_health_probes_in_parallel_with_a_small_bound() -> None:
    class SlowApi(_Api):
        def __init__(self) -> None:
            super().__init__()
            self.active = 0
            self.maximum_active = 0

        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            self.active += 1
            self.maximum_active = max(self.maximum_active, self.active)
            try:
                await asyncio.sleep(0.005)
                return []
            finally:
                self.active -= 1

    api = SlowApi()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})

    assert result.structured_content["ok"] is True
    assert 2 <= api.maximum_active <= 3
    assert len(api.calls) == len(ReadEndpoint)


@pytest.mark.anyio
async def test_health_stops_on_unavailable_and_bounds_total_duration(monkeypatch) -> None:
    monkeypatch.setattr(health_module, "_HEALTH_PROBE_TIMEOUT_SECONDS", 0.02)

    class UnavailableApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            if endpoint is ReadEndpoint.CLIENTS:
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True)
            await asyncio.sleep(10)
            return []

    api = UnavailableApi()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})

    assert result.structured_content["ok"] is True
    assert result.structured_content["data"]["itflow_available"] is False
    assert len(api.calls) <= 3
    assert all(
        value == "unavailable"
        for value in result.structured_content["data"]["read_endpoints"].values()
    )


@pytest.mark.anyio
async def test_health_reports_fixed_denial_source_without_upstream_text() -> None:
    class DeniedApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            reason = (
                "ITFlow refused the request."
                if endpoint is ReadEndpoint.CLIENTS
                else "An intermediary refused the request."
            )
            raise AppError(ErrorCode.UPSTREAM_DENIED, reason)

    async with Client(create_server(_app(DeniedApi()))) as client:
        result = await client.call_tool("itflow_health", {})

    data = result.structured_content["data"]
    assert data["itflow_available"] is True
    assert data["read_endpoints"][ReadEndpoint.CLIENTS.value] == "denied"
    assert data["read_endpoint_denial_reasons"] == {
        ReadEndpoint.CLIENTS.value: "ITFlow refused the request.",
        ReadEndpoint.PROJECTS.value: "An intermediary refused the request.",
        ReadEndpoint.TICKETS.value: "An intermediary refused the request.",
        ReadEndpoint.TASKS.value: "An intermediary refused the request.",
        ReadEndpoint.TICKET_REPLIES.value: "An intermediary refused the request.",
        ReadEndpoint.DOCUMENTS.value: "An intermediary refused the request.",
    }


def test_discovery_registers_sorted_modules_and_fails_on_import_or_register(
    monkeypatch, caplog
) -> None:
    import importlib
    from types import ModuleType

    import miautrix_itflow_mcp.server as server_module

    original_import = importlib.import_module
    seen: list[str] = []
    caplog.set_level("ERROR", logger="miautrix_itflow_mcp.server")

    def fake_import(name: str, package: str | None = None):
        if name == ".tools":
            return original_import(name, package)
        if name.endswith((".alpha", ".zeta")):
            module = ModuleType(name)
            module.register = lambda _mcp, _app: seen.append(name.rsplit(".", 1)[-1])
            return module
        if name.endswith(".no_register"):
            return ModuleType(name)
        raise ImportError("expected fake import failure")

    monkeypatch.setattr(server_module, "import_module", fake_import)
    monkeypatch.setattr(
        server_module,
        "iter_modules",
        lambda _path: [
            SimpleNamespace(name="zeta"),
            SimpleNamespace(name="_private"),
            SimpleNamespace(name="alpha"),
        ],
    )
    server_module.create_server(_app(_Api()))
    assert seen == ["alpha", "zeta"]

    monkeypatch.setattr(
        server_module, "iter_modules", lambda _path: [SimpleNamespace(name="broken")]
    )
    with pytest.raises(ImportError, match="expected fake"):
        server_module.create_server(_app(_Api()))
    assert "broken" in caplog.text
    monkeypatch.setattr(
        server_module,
        "iter_modules",
        lambda _path: [SimpleNamespace(name="no_register")],
    )
    with pytest.raises(RuntimeError, match="does not define register"):
        server_module.create_server(_app(_Api()))
    assert "no_register" in caplog.text
