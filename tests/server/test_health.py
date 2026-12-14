from __future__ import annotations

import asyncio
import time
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

    async def audit_refusal(self, *_args):
        return True


class _Identities:
    def current(self):
        return Identity("health-client", Role.READER, frozenset({0}))


class _Policy:
    def authorize_tool(self, _identity, _tool):
        return None


def _app(api: _Api, *, read_only: bool = True) -> AppContext:
    settings = SimpleNamespace(
        transport="stdio",
        read_only=read_only,
        itflow_base_url="http://127.0.0.1",
        allowed_client_ids=frozenset({0, 4}),
    )
    return cast(
        AppContext,
        SimpleNamespace(
            settings=settings,
            api=api,
            runner=_Runner(),
            identities=_Identities(),
            policy=_Policy(),
            admin_storage=None,
        ),
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.4.5.6", "loopback"),
        ("https://localhost:443", "loopback"),
        ("https://flow.miautrix.tech", "network"),
    ],
)
def test_health_route_identifies_loopback_by_host(url: str, expected: str) -> None:
    assert health_module._itflow_route(url) == expected


@pytest.mark.anyio
async def test_health_uses_valid_read_probes_and_reports_missing_endpoint() -> None:
    api = _Api()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})

    payload = result.structured_content
    assert payload is not None
    assert payload["ok"] is True
    assert payload["data"]["itflow_available"] is True
    assert payload["data"]["itflow_route"] == "loopback"
    assert payload["data"]["read_endpoints"]["projects/read.php"] == "missing"
    assert payload["data"]["read_endpoints"]["tasks/read.php"] == "denied"
    assert payload["data"]["read_endpoints"]["ticket_replies/read.php"] == "unavailable"
    assert payload["data"]["read_endpoints"]["clients/read.php"] == "available"
    assert (ReadEndpoint.TASKS, {"task_id": 1}) in api.calls
    assert (ReadEndpoint.TICKET_REPLIES, {"ticket_id": 1, "limit": 1}) in api.calls
    assert all(not endpoint.value.endswith("create.php") for endpoint, _ in api.calls)
    assert "Fake upstream detail" not in str(payload)


@pytest.mark.anyio
async def test_health_separates_reachable_from_authorized_when_every_read_is_denied() -> None:
    """ERR-050: a rejected API key must not read as a healthy ITFlow."""

    class DeniedApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            raise AppError(ErrorCode.UPSTREAM_DENIED, "ITFlow refused the request.")

    class KeepWarnings(_Runner):
        async def read(self, tool: ToolName, call):
            identity = Identity("health-client", Role.READER, frozenset({0}))
            outcome = await call(identity)
            return ToolResult(
                ok=True,
                entity_type=outcome.entity_type,
                data=outcome.data,
                warnings=outcome.warnings,
            )

    api = DeniedApi()
    app = _app(api)
    object.__setattr__(app, "runner", KeepWarnings())
    result = await health_module._health(app, health_module._Args())

    # ITFlow answered, so it is reachable; it authorised nothing, so reads do not work.
    assert result.data["itflow_available"] is True
    assert result.data["reads_authorized"] is False
    assert set(result.data["read_endpoints"].values()) == {"denied"}
    assert any("did not authorise any read" in warning for warning in result.warnings)


@pytest.mark.anyio
async def test_health_reports_reads_authorized_when_an_endpoint_answers() -> None:
    api = _Api()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})
    payload = result.structured_content
    assert payload["data"]["reads_authorized"] is True


@pytest.mark.anyio
async def test_health_reports_the_callers_own_effective_client_scope() -> None:
    """ERR-049: where an empty listing is diagnosed, since the listing stays silent.

    The identity may touch client 0 only; the global allowlist is {0, 4}. The caller
    is told the intersection, so it learns nothing about client 4, which it cannot read.
    """
    async with Client(create_server(_app(_Api()))) as client:
        result = await client.call_tool("itflow_health", {})
    data = result.structured_content["data"]
    assert data["effective_client_ids"] == [0]
    assert data["scope_narrowed_to_projects_or_tickets"] is False
    assert "4" not in str(data["effective_client_ids"])


@pytest.mark.anyio
async def test_health_reports_configured_read_only_mode() -> None:
    server = create_server(_app(_Api(), read_only=False))
    assert "untrusted data" in server.instructions
    async with Client(server) as client:
        result = await client.call_tool("itflow_health", {})
    assert result.structured_content["data"]["read_only"] is False


@pytest.mark.anyio
async def test_health_reports_active_sources_for_itflow_connection_values() -> None:
    app = _app(_Api())
    object.__setattr__(
        app,
        "admin_storage",
        SimpleNamespace(
            health_sources=lambda: _sources(),
        ),
    )
    async with Client(create_server(app)) as client:
        result = await client.call_tool("itflow_health", {})
    data = result.structured_content["data"]
    assert data["itflow_api_key_source"] == "mcp_secrets"
    assert data["itflow_base_url_source"] == "mcp_settings"
    assert data["itflow_host_header_source"] == "mcp_settings"


async def _sources() -> dict[str, str]:
    return {
        "itflow_api_key_source": "mcp_secrets",
        "itflow_base_url_source": "mcp_settings",
        "itflow_host_header_source": "mcp_settings",
    }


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
    assert len(api.calls) == len(ReadEndpoint) - 1


@pytest.mark.anyio
async def test_health_stops_on_unavailable_and_bounds_total_duration(monkeypatch) -> None:
    monkeypatch.setattr(health_module, "_HEALTH_PROBE_TIMEOUT_SECONDS", 0.02)

    class UnavailableApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            if endpoint is ReadEndpoint.CLIENTS:
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Could not reach ITFlow.", True)
            await asyncio.sleep(10)
            return []

    api = UnavailableApi()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})

    assert result.structured_content["ok"] is True
    assert result.structured_content["data"]["itflow_available"] is False
    assert len(api.calls) <= 3
    statuses = result.structured_content["data"]["read_endpoints"]
    assert statuses[ReadEndpoint.CLIENTS.value] == "unavailable"
    assert sum(value == "not_checked" for value in statuses.values()) == len(ReadEndpoint) - 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("state", "expected_calls"),
    [
        ("up", len(ReadEndpoint) - 1),
        ("closed_port", 1),
        ("wrong_key", len(ReadEndpoint) - 1),
        ("projects_404", len(ReadEndpoint) - 1),
        ("tasks_404", len(ReadEndpoint) - 1),
        ("slow", 3),
        ("html_520", len(ReadEndpoint) - 1),
        ("html_403", len(ReadEndpoint) - 1),
    ],
)
async def test_health_review_states_are_bounded_and_classified(
    state: str, expected_calls: int, monkeypatch
) -> None:
    if state == "slow":
        monkeypatch.setattr(health_module, "_HEALTH_PROBE_TIMEOUT_SECONDS", 0.03)

    class ScenarioApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            if state == "slow":
                await asyncio.sleep(0.2)
            if state == "closed_port":
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Could not reach ITFlow.", True)
            if state == "wrong_key":
                raise AppError(ErrorCode.UPSTREAM_DENIED, "ITFlow refused the request.")
            if state == "html_403":
                raise AppError(ErrorCode.UPSTREAM_DENIED, "An intermediary refused the request.")
            if state == "projects_404" and endpoint is ReadEndpoint.PROJECTS:
                raise AppError(ErrorCode.UNSUPPORTED, "missing")
            if state == "tasks_404" and endpoint is ReadEndpoint.TASKS:
                raise AppError(ErrorCode.UNSUPPORTED, "missing")
            if state == "html_520" and endpoint is ReadEndpoint.CLIENTS:
                raise AppError(
                    ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow answered with an error.", True
                )
            return []

    api = ScenarioApi()
    started = time.perf_counter()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})
    elapsed = time.perf_counter() - started
    data = result.structured_content["data"]

    assert len(api.calls) == expected_calls
    # One budget for every state. The "slow" case used to get 0.15s, which is tight enough
    # that a loaded machine failed it while the code was correct (ERR-057): the probe sleeps
    # 0.2s per call and is cut off at 0.03s, so an unbounded probe could not finish three
    # calls in under 0.6s. 0.5s still proves the bound and stops the suite from lying under
    # load. What the timeout actually did is asserted deterministically below:
    # len(api.calls) == 3 and probe_timed_out is True.
    assert elapsed < 0.5, f"{state} took {elapsed:.3f}s"
    if state == "up":
        assert data["itflow_available"] is True
        assert set(data["read_endpoints"].values()) == {"available"}
    elif state == "closed_port":
        assert data["itflow_available"] is False
        assert data["read_endpoints"][ReadEndpoint.CLIENTS.value] == "unavailable"
        assert (
            sum(value == "not_checked" for value in data["read_endpoints"].values())
            == len(ReadEndpoint) - 2
        )
    elif state == "wrong_key":
        assert data["itflow_available"] is True
        assert set(data["read_endpoints"].values()) == {"denied"}
    elif state in {"projects_404", "tasks_404"}:
        missing = ReadEndpoint.PROJECTS if state == "projects_404" else ReadEndpoint.TASKS
        assert data["itflow_available"] is True
        assert data["read_endpoints"][missing.value] == "missing"
        assert (
            sum(value == "available" for value in data["read_endpoints"].values())
            == len(ReadEndpoint) - 2
        )
    elif state == "slow":
        assert data["itflow_available"] is False
        assert data["probe_timed_out"] is True
        assert set(data["read_endpoints"].values()) == {"not_checked"}
    elif state == "html_520":
        assert data["itflow_available"] is True
        assert data["read_endpoints"][ReadEndpoint.CLIENTS.value] == "unavailable"
        assert (
            sum(value == "available" for value in data["read_endpoints"].values())
            == len(ReadEndpoint) - 2
        )
    else:
        assert state == "html_403"
        assert data["itflow_available"] is False
        assert set(data["read_endpoints"].values()) == {"denied"}
    if state != "slow":
        assert data["probe_timed_out"] is False


def test_health_probe_deadline_is_ten_seconds() -> None:
    assert health_module._HEALTH_PROBE_TIMEOUT_SECONDS == 10.0


@pytest.mark.anyio
async def test_health_expiry_marks_unfinished_probes_not_checked(monkeypatch) -> None:
    # The margins are wide on purpose: a loaded machine can overshoot a sleep by tens of
    # milliseconds, and this test is about which probes finish, not about how fast they do.
    monkeypatch.setattr(health_module, "_HEALTH_PROBE_TIMEOUT_SECONDS", 0.6)

    class DelayedApi(_Api):
        async def read(self, endpoint: ReadEndpoint, params=None):
            self.calls.append((endpoint, dict(params or {})))
            await asyncio.sleep(
                0.05
                if endpoint
                in {
                    ReadEndpoint.CLIENTS,
                    ReadEndpoint.PROJECTS,
                    ReadEndpoint.TICKETS,
                }
                else 3.0
            )
            return []

    api = DelayedApi()
    started = time.perf_counter()
    async with Client(create_server(_app(api))) as client:
        result = await client.call_tool("itflow_health", {})
    elapsed = time.perf_counter() - started
    data = result.structured_content["data"]

    assert elapsed < 2.0, f"probe deadline took {elapsed:.3f}s"
    assert data["probe_timed_out"] is True
    statuses = data["read_endpoints"]
    assert sum(value == "available" for value in statuses.values()) == 3
    # Everything probed that was not one of the three fast endpoints.
    assert sum(value == "not_checked" for value in statuses.values()) == len(ReadEndpoint) - 4
    assert data["itflow_available"] is True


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
    # Every probed endpoint, derived rather than listed: a new read endpoint must not
    # silently drop out of this assertion. Credentials is the only one never probed.
    assert data["read_endpoint_denial_reasons"] == {
        endpoint.value: (
            "ITFlow refused the request."
            if endpoint is ReadEndpoint.CLIENTS
            else "An intermediary refused the request."
        )
        for endpoint in ReadEndpoint
        if endpoint is not ReadEndpoint.CREDENTIALS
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
