from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import miautrix_itflow_mcp.__main__ as entrypoint
from miautrix_itflow_mcp.config import Settings
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.ports import AppContext


class _Context:
    def __init__(self, events: list[str], *, fail: bool = False) -> None:
        self.events = events
        self.fail = fail

    async def __aenter__(self) -> AppContext:
        self.events.append("enter")
        if self.fail:
            raise AppError(ErrorCode.UNSUPPORTED, "safe entry failure")
        return cast(AppContext, SimpleNamespace())

    async def __aexit__(self, *_exc: object) -> None:
        self.events.append("exit")


def _factory(events: list[str]):
    def provide(_settings: Settings) -> _Context:
        return _Context(events)

    return provide


def test_injected_context_wraps_normal_transport() -> None:
    events: list[str] = []

    async def transport(_app: AppContext, _settings: Settings) -> None:
        events.append("transport")

    entrypoint._run(
        cast(Settings, SimpleNamespace(transport="stdio", tls_cert_file=None, tls_key_file=None)),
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
            cast(
                Settings, SimpleNamespace(transport="stdio", tls_cert_file=None, tls_key_file=None)
            ),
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
            cast(
                Settings, SimpleNamespace(transport="stdio", tls_cert_file=None, tls_key_file=None)
            ),
            context_factory=_factory(events),
            transport_runner=transport,
        )
    assert events == ["enter", "transport", "exit"]


def test_tls_validation_happens_before_context_entry(tmp_path: Path) -> None:
    events: list[str] = []
    settings = cast(
        Settings,
        SimpleNamespace(
            transport="stdio",
            tls_cert_file=tmp_path / "bad-cert.pem",
            tls_key_file=tmp_path / "bad-key.pem",
        ),
    )
    with pytest.raises(AppError, match="certificate or key could not be loaded"):
        entrypoint._run(settings, context_factory=_factory(events))
    assert events == []


@pytest.mark.parametrize("bind", ["localhost", "127.0.0.1", "::1"])
def test_loopback_listener_does_not_require_tls_files(bind: str) -> None:
    settings = cast(
        Settings,
        SimpleNamespace(bind=bind, tls_cert_file=None, tls_key_file=None),
    )
    assert entrypoint._load_tls_context(settings) is None


def test_network_listener_requires_tls_files(tmp_path: Path) -> None:
    settings = cast(
        Settings,
        SimpleNamespace(
            bind="10.11.1.30",
            tls_cert_file=None,
            tls_key_file=None,
        ),
    )
    with pytest.raises(AppError, match="network listener requires"):
        entrypoint._load_tls_context(settings)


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
        cast(
            Settings,
            SimpleNamespace(
                transport="http", bind="127.0.0.1", port=8765, tls_cert_file=None, tls_key_file=None
            ),
        ),
        context_factory=_factory(events),
    )
    assert events == ["enter", f"signal:{received_signal}", "exit"]


def test_context_entry_failure_logs_safe_reason_and_returns_nonzero(
    monkeypatch, caplog, capsys
) -> None:
    settings = cast(Settings, SimpleNamespace(tls_cert_file=None, tls_key_file=None))

    def fail_on_entry(_settings: Settings) -> _Context:
        return _Context([], fail=True)

    monkeypatch.setattr(entrypoint, "load_settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_build_context", fail_on_entry)
    monkeypatch.setattr(sys, "argv", ["miautrix-itflow-mcp", "run"])
    caplog.set_level("ERROR", logger="miautrix_itflow_mcp")
    code = entrypoint.main()
    assert code == 1
    assert "AppError" in caplog.text
    assert "safe entry failure" in caplog.text
    assert "secret" not in caplog.text.lower()
    assert capsys.readouterr().out == ""


def test_untrusted_exception_text_is_not_logged(monkeypatch, caplog) -> None:
    settings = cast(Settings, SimpleNamespace(tls_cert_file=None, tls_key_file=None))

    class SecretContext:
        async def __aenter__(self) -> AppContext:
            raise RuntimeError("FAKE_BEARER_SECRET")

        async def __aexit__(self, *_exc: object) -> None:
            return None

    def fail_on_entry(_settings: Settings) -> SecretContext:
        return SecretContext()

    monkeypatch.setattr(entrypoint, "load_settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "_build_context", fail_on_entry)
    monkeypatch.setattr(sys, "argv", ["miautrix-itflow-mcp", "run"])
    caplog.set_level("ERROR", logger="miautrix_itflow_mcp")
    assert entrypoint.main() == 1
    assert "RuntimeError" in caplog.text
    assert "FAKE_BEARER_SECRET" not in caplog.text


def test_main_logs_to_stderr_only_in_a_subprocess() -> None:
    script = textwrap.dedent(
        """
        import miautrix_itflow_mcp.__main__ as entry
        from types import SimpleNamespace
        from miautrix_itflow_mcp.errors import AppError, ErrorCode
        class Context:
            async def __aenter__(self):
                raise AppError(ErrorCode.UNSUPPORTED, 'safe startup reason')
            async def __aexit__(self, *args): pass
        entry.load_settings = lambda: SimpleNamespace(tls_cert_file=None, tls_key_file=None)
        entry._build_context = lambda _settings: Context()
        raise SystemExit(entry.main())
        """
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "safe startup reason" in result.stderr


def test_main_sets_httpx_loggers_and_keyboard_interrupt_is_clean(monkeypatch) -> None:
    monkeypatch.setattr(entrypoint, "load_settings", lambda: cast(Settings, SimpleNamespace()))
    monkeypatch.setattr(
        entrypoint, "_run", lambda _settings: (_ for _ in ()).throw(KeyboardInterrupt)
    )
    monkeypatch.setattr(sys, "argv", ["miautrix-itflow-mcp", "run"])
    assert entrypoint.main() == 0
    assert __import__("logging").getLogger("httpx").level == __import__("logging").WARNING
    assert __import__("logging").getLogger("httpcore").level == __import__("logging").WARNING


def test_second_shutdown_signal_forces_server_exit() -> None:
    class Transport:
        def __init__(self) -> None:
            self.aborted = False

        def abort(self) -> None:
            self.aborted = True

    transport = Transport()
    connection = SimpleNamespace(transport=transport)
    server = SimpleNamespace(
        should_exit=False, force_exit=False, server_state=SimpleNamespace(connections=[connection])
    )
    entrypoint._stop_server_on_signal(server, signal.SIGTERM, None)
    assert server.should_exit is True and server.force_exit is False
    entrypoint._stop_server_on_signal(server, signal.SIGTERM, None)
    assert server.should_exit is True and server.force_exit is True
    assert transport.aborted is True


def test_stdio_signal_exit_closes_stack_and_uses_failure_exit_code(monkeypatch) -> None:
    codes: list[int] = []
    monkeypatch.setattr(entrypoint.os, "_exit", codes.append)
    stack = AsyncExitStack()
    events: list[str] = []
    asyncio.run(stack.__aenter__())
    stack.callback(lambda: events.append("closed"))
    asyncio.run(entrypoint._exit_stdio_after_signal(stack))
    assert events == ["closed"]
    assert codes == [0]

    async def failed_close() -> None:
        raise RuntimeError("safe test failure")

    failed_stack = AsyncExitStack()
    asyncio.run(failed_stack.__aenter__())
    failed_stack.push_async_callback(failed_close)
    asyncio.run(entrypoint._exit_stdio_after_signal(failed_stack))
    assert codes == [0, 1]


def test_stdio_transport_cancellation_is_reraised() -> None:
    class CancelledTransport:
        async def run_stdio_async(self) -> None:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(entrypoint._run_stdio(CancelledTransport()))


def test_stdio_graceful_deadline_is_ten_seconds() -> None:
    assert entrypoint.STDIO_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS == 10


def _process_env(tmp_path: Path, transport: str, port: int) -> dict[str, str]:
    import hashlib
    import os

    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(b'fake-token').hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    values = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_API_KEY": "fake-example-key",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "reader",
        "MCP_ALLOWED_CLIENT_IDS": "0",
        "MCP_DB_PATH": str(tmp_path / "operations.sqlite3"),
        "MCP_TRANSPORT": transport,
    }
    if port:
        values["MCP_PORT"] = str(port)
        values["MCP_ALLOWED_HOSTS"] = f"127.0.0.1:{port}"
    env.update(values)
    return env


def _main_script(marker: Path, *, graceful_timeout: int = 1, exit_delay: float = 0) -> str:
    return textwrap.dedent(
        f"""
        from pathlib import Path
        from types import SimpleNamespace
        import asyncio
        import miautrix_itflow_mcp.__main__ as entry
        class Api:
            async def read(self, endpoint, params=None): return []
        class Runner:
            async def read(self, tool, call): raise RuntimeError('unused')
        class Context:
            def __init__(self, settings): self.settings = settings
            async def __aenter__(self):
                return SimpleNamespace(settings=self.settings, api=Api(), runner=Runner())
            async def __aexit__(self, *args):
                await asyncio.sleep({exit_delay!r})
                path = Path({str(marker)!r})
                path.write_text(path.read_text() + 'x' if path.exists() else 'closed')
        entry._build_context = lambda settings: Context(settings)
        original_http_server = entry._create_http_server
        entry._create_http_server = lambda mcp, settings, *, tls_context: original_http_server(
            mcp, settings, tls_context=tls_context,
            graceful_timeout_seconds={graceful_timeout!r})
        original_stdio = entry._run_stdio
        async def signal_ready(mcp, shutdown_after_signal=None):
            original_signal = entry.signal.signal
            installed = set()
            def tracked_signal(sig, handler):
                result = original_signal(sig, handler)
                if handler not in (entry.signal.SIG_DFL, entry.signal.SIG_IGN):
                    installed.add(sig)
                    if set(entry._handled_signals()).issubset(installed):
                        Path({str(marker.with_suffix(".ready"))!r}).write_text('ready')
                return result
            entry.signal.signal = tracked_signal
            await original_stdio(mcp, shutdown_after_signal)
        entry._run_stdio = signal_ready
        raise SystemExit(entry.main())
        """
    )


@pytest.mark.parametrize("received_signal", ["term", "interrupt"])
def test_real_http_process_exits_context_on_signal(tmp_path: Path, received_signal: str) -> None:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    marker = tmp_path / "context-exited"
    env = _process_env(tmp_path, "http", port)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _main_script(marker)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )
    try:
        import httpx2

        for _ in range(100):
            try:
                if httpx2.get(f"http://127.0.0.1:{port}/healthz", timeout=0.2).status_code == 200:
                    break
            except httpx2.HTTPError:
                time.sleep(0.05)
        else:
            pytest.fail("HTTP subprocess did not start")
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        elif received_signal == "term":
            process.send_signal(signal.SIGTERM)
        else:
            process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr
        assert marker.read_text(encoding="utf-8") == "closed"
        assert stdout == ""
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize("send_second_signal", [False, True])
def test_slow_post_does_not_block_signal_context_exit(
    tmp_path: Path, send_second_signal: bool
) -> None:
    if os.name == "nt" and send_second_signal:
        pytest.skip("Windows CTRL_BREAK is not reliably delivered a second time to subprocesses")
    import socket

    import httpx2

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    marker = tmp_path / "slow-post-context-exited"
    env = _process_env(tmp_path, "http", port)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    graceful_timeout = 10 if send_second_signal else 1
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _main_script(marker, graceful_timeout=graceful_timeout)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )
    slow_connection: socket.socket | None = None
    try:
        for _ in range(100):
            try:
                response = httpx2.get(f"http://127.0.0.1:{port}/healthz", timeout=0.2)
                if response.status_code == 200:
                    break
            except httpx2.HTTPError:
                time.sleep(0.05)
        else:
            pytest.fail("HTTP subprocess did not start")
        slow_connection = socket.create_connection(("127.0.0.1", port), timeout=2)
        slow_connection.sendall(
            (
                f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                "Authorization: Bearer fake-token\r\n"
                "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{"
            ).encode()
        )
        time.sleep(0.15)
        started = time.monotonic()
        signal_to_send = signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM
        process.send_signal(signal_to_send)
        if send_second_signal:
            time.sleep(0.5)
            process.send_signal(signal_to_send)
        _, stderr = process.communicate(timeout=6)
        elapsed = time.monotonic() - started
        assert process.returncode == 0, stderr
        assert marker.read_text(encoding="utf-8") == "closed"
        assert elapsed < (2 if send_second_signal else 4)
    finally:
        if slow_connection is not None:
            slow_connection.close()
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize("received_signal", ["term", "interrupt"])
@pytest.mark.parametrize("initialize_first", [False, True])
def test_real_stdio_process_exits_context_on_signal_with_stdin_open(
    tmp_path: Path, received_signal: str, initialize_first: bool
) -> None:
    import json

    marker = tmp_path / "stdio-context-exited"
    env = _process_env(tmp_path, "stdio", 0)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _main_script(marker)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )
    try:
        ready = marker.with_suffix(".ready")
        for _ in range(200):
            if ready.exists():
                break
            if process.poll() is not None:
                pytest.fail("stdio subprocess exited before starting the transport")
            time.sleep(0.05)
        else:
            pytest.fail("stdio subprocess did not start")
        if initialize_first:
            assert process.stdin is not None
            assert process.stdout is not None
            request = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "round5-test", "version": "1"},
                },
            }
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            response = json.loads(process.stdout.readline())
            assert response["id"] == 1
            assert "result" in response
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        elif received_signal == "term":
            process.send_signal(signal.SIGTERM)
        else:
            process.send_signal(signal.SIGINT)
        # Keep stdin open across signal delivery. The SDK's reader thread is
        # blocked there, so communicate() would mask the lifecycle bug.
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(
                f"stdio process hung after signal; marker={marker.exists()}, "
                f"stdout={stdout!r}, stderr={stderr!r}"
            )
        stdout = process.stdout.read() if process.stdout is not None else ""
        stderr = process.stderr.read() if process.stderr is not None else ""
        assert process.returncode == 0, stderr
        assert marker.read_text(encoding="utf-8") == "closed"
        assert stdout == ""
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdin is not None:
            process.stdin.close()


@pytest.mark.parametrize("received_signal", ["term", "interrupt"])
def test_second_stdio_signal_aborts_cleanup_with_stdin_open(
    tmp_path: Path, received_signal: str
) -> None:
    if os.name == "nt":
        pytest.skip("This test exercises POSIX SIGTERM and SIGINT handling.")
    marker = tmp_path / "second-signal-context-exited"
    env = _process_env(tmp_path, "stdio", 0)
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _main_script(marker, exit_delay=3)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = marker.with_suffix(".ready")
        for _ in range(200):
            if ready.exists():
                break
            if process.poll() is not None:
                pytest.fail("stdio subprocess exited before installing signal handlers")
            time.sleep(0.05)
        else:
            pytest.fail("stdio subprocess did not install signal handlers")

        sig = signal.SIGTERM if received_signal == "term" else signal.SIGINT
        process.send_signal(sig)
        time.sleep(0.4)
        started = time.monotonic()
        process.send_signal(sig)
        process.wait(timeout=2)
        elapsed = time.monotonic() - started
        assert process.returncode == 1
        assert elapsed < 1.5
        assert not marker.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdin is not None:
            process.stdin.close()
