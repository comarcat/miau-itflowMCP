from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import miautrix_itflow_mcp.__main__ as entrypoint
import miautrix_itflow_mcp.identity as identity_module
import miautrix_itflow_mcp.policy as policy_module
import miautrix_itflow_mcp.runner as runner_module
import miautrix_itflow_mcp.runtime as runtime_module
import miautrix_itflow_mcp.storage as storage_module


class _Resources:
    def __init__(self, monkeypatch, *, fail_on: str | None = None) -> None:
        self.events: list[str] = []
        self.fail_on = fail_on
        owner = self

        class Database:
            def __init__(self, _path: Path) -> None:
                owner.events.append("db:init")

            async def start(self) -> None:
                owner.events.append("db:start")

            async def close(self) -> None:
                owner.events.append("db:close")
                if owner.fail_on == "db:close":
                    raise RuntimeError("db close failure")

            async def admin_read(self, _callback: Any) -> None:
                return None

            def is_created_by_mcp(self, _project_id: int) -> bool:
                return False

        class Api:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                owner.events.append("api:init")
                if owner.fail_on == "api:init":
                    raise RuntimeError("api startup failure")

            async def aclose(self) -> None:
                owner.events.append("api:close")
                if owner.fail_on == "api:close":
                    raise RuntimeError("api close failure")

        class Runtime:
            def __init__(self, _settings: Any, _identity_keys: Any = None) -> None:
                self.settings = _settings
                self._api = Api()

            def current(self) -> Any:
                return self.settings

            async def close(self) -> None:
                await self._api.aclose()

        class RuntimeApi(Api):
            def __init__(self, runtime: Any) -> None:
                self.runtime = runtime

            async def aclose(self) -> None:
                owner.events.append("api:close")
                if owner.fail_on == "api:close":
                    raise RuntimeError("api close failure")

        class Identity:
            def __init__(self, _settings: Any, *_args: Any) -> None:
                owner.events.append("identity:init")

        class Policy:
            def __init__(self, _settings: Any, _database: Any) -> None:
                owner.events.append("policy:init")

        class Runner:
            def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                owner.events.append("runner:init")
                if owner.fail_on == "runner:init":
                    raise RuntimeError("runner startup failure")

            async def shutdown(self) -> None:
                owner.events.append("runner:close")
                if owner.fail_on == "runner:close":
                    raise RuntimeError("runner close failure")

        monkeypatch.setattr(storage_module, "Database", Database)
        monkeypatch.setattr(runtime_module, "RuntimeSnapshot", Runtime)
        monkeypatch.setattr(runtime_module, "RuntimeITFlowApi", RuntimeApi)
        monkeypatch.setattr(identity_module, "StdioIdentityProvider", Identity)
        monkeypatch.setattr(identity_module, "HttpIdentityProvider", Identity)
        monkeypatch.setattr(policy_module, "DefaultPolicy", Policy)
        monkeypatch.setattr(runner_module, "OperationRunner", Runner)


def _settings(transport: str = "stdio") -> Any:
    return SimpleNamespace(
        db_path=Path("state.sqlite3"),
        transport=transport,
        stdio_identity="reader",
    )


@pytest.mark.anyio
async def test_build_context_composes_without_network_and_closes_in_order(monkeypatch) -> None:
    fake = _Resources(monkeypatch)
    async with entrypoint._build_context(cast(Any, _settings())) as app:
        assert app.api is not None and app.policy is not None and app.identities is not None
        assert fake.events == [
            "db:init",
            "db:start",
            "api:init",
            "identity:init",
            "policy:init",
            "runner:init",
        ]
        assert not any(event.endswith(":request") for event in fake.events)
    assert fake.events[-3:] == ["runner:close", "api:close", "db:close"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fail_on", "cleanup"),
    [
        ("api:init", ["db:close"]),
        ("runner:init", ["api:close", "db:close"]),
    ],
)
async def test_build_context_closes_acquired_resources_after_start_failure(
    monkeypatch, fail_on: str, cleanup: list[str]
) -> None:
    fake = _Resources(monkeypatch, fail_on=fail_on)
    with pytest.raises(RuntimeError, match="startup failure"):
        async with entrypoint._build_context(cast(Any, _settings())):
            pytest.fail("composition unexpectedly yielded")
    assert fake.events[-len(cleanup) :] == cleanup


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fail_on", "expected_cleanup"),
    [
        ("runner:close", ["runner:close", "api:close", "db:close"]),
        ("api:close", ["runner:close", "api:close", "db:close"]),
        ("db:close", ["runner:close", "api:close", "db:close"]),
    ],
)
async def test_build_context_closes_every_resource_once_when_close_raises(
    monkeypatch, fail_on: str, expected_cleanup: list[str]
) -> None:
    fake = _Resources(monkeypatch, fail_on=fail_on)
    with pytest.raises(RuntimeError, match="close failure"):
        async with entrypoint._build_context(cast(Any, _settings())):
            pass
    assert fake.events[-3:] == expected_cleanup
    assert all(fake.events.count(name) == 1 for name in expected_cleanup)
