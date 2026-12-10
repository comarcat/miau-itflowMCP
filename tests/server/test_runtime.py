from __future__ import annotations

import asyncio
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest

import miautrix_itflow_mcp.__main__ as entrypoint
from miautrix_itflow_mcp.config import Settings
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.ports import AppContext


def _factory(events: list[str]):
    @asynccontextmanager
    async def provide(_settings: Settings) -> AsyncIterator[AppContext]:
        events.append("enter")
        try:
            yield cast(AppContext, SimpleNamespace())
        finally:
            events.append("exit")

    return provide


def test_build_context_fails_closed_until_integration() -> None:
    async def enter() -> None:
        async with entrypoint._build_context(cast(Settings, SimpleNamespace())):
            pytest.fail("the incomplete runtime must not yield a partial service")

    with pytest.raises(AppError, match="pending integration"):
        asyncio.run(enter())


def test_injected_context_wraps_normal_transport() -> None:
    events: list[str] = []

    async def transport(_app: AppContext, _settings: Settings) -> None:
        events.append("transport")

    entrypoint._run(
        cast(Settings, SimpleNamespace(transport="stdio")),
        context_factory=_factory(events),
        transport_runner=transport,
    )
    assert events == ["enter", "transport", "exit"]


def test_context_exits_when_transport_raises() -> None:
    events: list[str] = []

    async def transport(_app: AppContext, _settings: Settings) -> None:
        events.append("transport")
        raise RuntimeError("transport failure")

    with pytest.raises(RuntimeError, match="transport failure"):
        entrypoint._run(
            cast(Settings, SimpleNamespace(transport="stdio")),
            context_factory=_factory(events),
            transport_runner=transport,
        )
    assert events == ["enter", "transport", "exit"]


def test_context_exits_when_transport_is_cancelled() -> None:
    events: list[str] = []

    async def transport(_app: AppContext, _settings: Settings) -> None:
        events.append("transport")
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        entrypoint._run(
            cast(Settings, SimpleNamespace(transport="stdio")),
            context_factory=_factory(events),
            transport_runner=transport,
        )
    assert events == ["enter", "transport", "exit"]


@pytest.mark.parametrize("received_signal", [signal.SIGTERM, signal.SIGINT])
def test_http_signal_shutdown_exits_context(received_signal, monkeypatch) -> None:
    events: list[str] = []
    import uvicorn

    monkeypatch.setattr("miautrix_itflow_mcp.server.create_server", lambda _app: object())
    monkeypatch.setattr(
        "miautrix_itflow_mcp.server.create_http_app", lambda _mcp, _settings: object()
    )

    class _Server:
        def __init__(self, _config) -> None:
            self.should_exit = False

        def handle_exit(self, sig, _frame) -> None:
            events.append(f"signal:{sig}")
            self.should_exit = True

        async def serve(self) -> None:
            assert events[-1] == "enter"
            self.handle_exit(received_signal, None)

    monkeypatch.setattr(uvicorn, "Config", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(uvicorn, "Server", _Server)
    entrypoint._run(
        cast(Settings, SimpleNamespace(transport="http", bind="127.0.0.1", port=8765)),
        context_factory=_factory(events),
    )
    assert events == ["enter", f"signal:{received_signal}", "exit"]


def test_context_entry_failure_logs_safe_reason_and_returns_nonzero(monkeypatch, caplog) -> None:
    settings = cast(Settings, SimpleNamespace())

    @asynccontextmanager
    async def fail_on_entry(_settings: Settings) -> AsyncIterator[AppContext]:
        raise AppError(ErrorCode.UNSUPPORTED, "Runtime composition is pending integration.")
        yield cast(AppContext, SimpleNamespace())

    monkeypatch.setattr(entrypoint, "load_settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_build_context", fail_on_entry)
    monkeypatch.setattr(sys, "argv", ["miautrix-itflow-mcp", "run"])
    caplog.set_level("ERROR", logger="miautrix_itflow_mcp")
    code = entrypoint.main()
    assert code == 1
    assert "AppError" in caplog.text
    assert "Runtime composition is pending integration." in caplog.text
    assert "secret" not in caplog.text.lower()


def test_untrusted_exception_text_is_not_logged(monkeypatch, caplog) -> None:
    settings = cast(Settings, SimpleNamespace())

    @asynccontextmanager
    async def fail_on_entry(_settings: Settings) -> AsyncIterator[AppContext]:
        raise RuntimeError("FAKE_BEARER_SECRET")
        yield cast(AppContext, SimpleNamespace())

    monkeypatch.setattr(entrypoint, "load_settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_build_context", fail_on_entry)
    monkeypatch.setattr(sys, "argv", ["miautrix-itflow-mcp", "run"])
    caplog.set_level("ERROR", logger="miautrix_itflow_mcp")
    assert entrypoint.main() == 1
    assert "RuntimeError" in caplog.text
    assert "FAKE_BEARER_SECRET" not in caplog.text
