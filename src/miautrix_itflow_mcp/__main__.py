"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import ipaddress
import logging
import os
import secrets
import signal
import sqlite3
import ssl
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
    contextmanager,
)
from types import FrameType
from typing import Any

from .config import ConfigError, Settings, load_settings
from .errors import AppError, ErrorCode
from .ports import AppContext
from .storage.database import MIGRATIONS_DIR

logger = logging.getLogger("miautrix_itflow_mcp")
ContextFactory = Callable[[Settings], AbstractAsyncContextManager[AppContext]]
TransportRunner = Callable[[AppContext, Settings], Awaitable[None]]
HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 10
STDIO_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 10


class _SignalState:
    def __init__(self) -> None:
        self.received: int | None = None


def _bind_literal(bind: str) -> str:
    """Replace localhost with a loopback IP so bind checks never depend on DNS."""
    if bind.lower() == "localhost":
        return "127.0.0.1"
    return bind.strip("[]")


def _bind_is_loopback(bind: str) -> bool:
    try:
        return ipaddress.ip_address(_bind_literal(bind)).is_loopback
    except ValueError:
        return False


def _handled_signals() -> tuple[signal.Signals, ...]:
    values = [signal.SIGTERM, signal.SIGINT]
    if hasattr(signal, "SIGBREAK"):
        values.append(signal.SIGBREAK)
    return tuple(values)


@contextmanager
def _shutdown_signal_handlers(handler: Callable[[int, FrameType | None], None]) -> Iterator[None]:
    """Install temporary shutdown handlers and always restore process handlers."""
    original = {sig: signal.getsignal(sig) for sig in _handled_signals()}
    try:
        for sig in original:
            signal.signal(sig, handler)
        yield
    finally:
        for sig, previous in original.items():
            signal.signal(sig, previous)


async def _run_stdio(
    mcp: Any, shutdown_after_signal: Callable[[], Awaitable[None]] | None = None
) -> None:
    task = asyncio.create_task(mcp.run_stdio_async())
    stopped = asyncio.Event()
    state = _SignalState()
    loop = asyncio.get_running_loop()

    def stop(sig: int, _frame: FrameType | None) -> None:
        if state.received is not None:
            # The graceful exit stack is already being run. A further signal
            # explicitly requests an immediate process stop.
            _flush_before_exit()
            os._exit(1)
        state.received = sig

        def cancel_transport() -> None:
            task.cancel()
            stopped.set()

        # signal.signal callbacks run on the interpreter's main thread, but
        # Event.set alone does not wake asyncio's selector on every platform.
        loop.call_soon_threadsafe(cancel_transport)

    with _shutdown_signal_handlers(stop):
        signal_task = asyncio.create_task(stopped.wait())
        try:
            done, _pending = await asyncio.wait(
                (task, signal_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task in done:
                if state.received is not None:
                    task.add_done_callback(_retrieve_task_exception)
                    if shutdown_after_signal is not None:
                        await shutdown_after_signal()
                    raise _StdioSignalStop
                await task
                return
        finally:
            signal_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await signal_task
        # Do not await this task: the SDK's stdin reader is a blocking thread
        # and asyncio.run() cannot join it. The caller must close the context
        # and terminate the process after its resources have shut down.
        task.add_done_callback(_retrieve_task_exception)
        if shutdown_after_signal is not None:
            await shutdown_after_signal()
        raise _StdioSignalStop


class _StdioSignalStop(Exception):
    """Internal signal used to close the service stack before os._exit."""


def _retrieve_task_exception(task: asyncio.Task[None]) -> None:
    with contextlib.suppress(asyncio.CancelledError, Exception):
        task.exception()


def _flush_before_exit() -> None:
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()


async def _exit_stdio_after_signal(stack: AsyncExitStack) -> None:
    exit_code = 0
    try:
        async with asyncio.timeout(STDIO_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS):
            await stack.aclose()
    except BaseException:
        exit_code = 1
    _flush_before_exit()
    os._exit(exit_code)


def _load_tls_context(settings: Settings) -> ssl.SSLContext | None:
    """Load the configured certificate before the application context is opened."""
    if (settings.tls_cert_file is None) != (settings.tls_key_file is None):
        raise AppError(
            ErrorCode.INVALID_INPUT,
            "MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE must be configured together.",
        )
    exposed = not _bind_is_loopback(getattr(settings, "bind", "127.0.0.1"))
    if settings.tls_cert_file is None or settings.tls_key_file is None:
        if exposed:
            raise AppError(
                ErrorCode.INVALID_INPUT,
                "A network listener requires MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE.",
            )
        return None
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(
            certfile=str(settings.tls_cert_file),
            keyfile=str(settings.tls_key_file),
        )
    except (OSError, ssl.SSLError) as exc:
        raise AppError(
            ErrorCode.INVALID_INPUT,
            "The configured MCP TLS certificate or key could not be loaded.",
        ) from exc
    return context


def _create_http_server(
    mcp: Any,
    settings: Settings,
    *,
    tls_context: ssl.SSLContext | None,
    graceful_timeout_seconds: int = HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
) -> Any:
    """Create Uvicorn with exact bind, bounded HTTP sessions, and optional TLS 1.2+."""
    import uvicorn

    from .server import create_http_app

    exposed = not _bind_is_loopback(settings.bind)
    if exposed and tls_context is None:
        raise AppError(
            ErrorCode.INVALID_INPUT,
            "A network listener requires MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE.",
        )

    class SignalSafeServer(uvicorn.Server):
        @contextmanager
        def capture_signals(self) -> Iterator[None]:
            # We install our own handlers so Uvicorn cannot re-raise captured signals.
            yield

    def ssl_context_factory(_config: Any, _factory: Callable[[], ssl.SSLContext]) -> ssl.SSLContext:
        if tls_context is None:
            raise RuntimeError("TLS context was not initialized.")
        return tls_context

    config = uvicorn.Config(
        create_http_app(mcp, settings),
        host=_bind_literal(settings.bind),
        port=settings.port,
        log_level="info",
        access_log=False,
        proxy_headers=False,
        timeout_graceful_shutdown=graceful_timeout_seconds,
        ssl_certfile=str(settings.tls_cert_file) if settings.tls_cert_file is not None else None,
        ssl_keyfile=str(settings.tls_key_file) if settings.tls_key_file is not None else None,
        ssl_context_factory=ssl_context_factory if tls_context is not None else None,
    )
    return SignalSafeServer(config)


def _stop_server_on_signal(server: Any, sig: int, _frame: FrameType | None) -> None:
    if server.should_exit:
        server.force_exit = True
        for connection in tuple(server.server_state.connections):
            transport = getattr(connection, "transport", None)
            if transport is not None:
                transport.abort()
    else:
        server.should_exit = True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="miautrix-itflow-mcp")
    parser.add_argument("command", nargs="?", choices=("run", "check", "new-token"), default="run")
    return parser


def _check_state(settings: Settings) -> None:
    """Read-only validation of state-directory permissions and SQLite schema version."""
    state_dir = settings.db_path.parent
    writable = state_dir.is_dir() and os.access(state_dir, os.W_OK)
    if os.name == "posix" and state_dir.is_dir():
        try:
            writable = writable and bool(state_dir.stat().st_mode & 0o222)
        except OSError:
            writable = False
    if not writable:
        raise ConfigError(["MCP_DB_PATH: state directory is not writable."])

    if not settings.db_path.exists():
        return
    latest = max(
        (int(path.name[:3]) for path in MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")),
        default=0,
    )
    uri = f"{settings.db_path.resolve().as_uri()}?mode=ro&immutable=1"
    try:
        connection = sqlite3.connect(uri, uri=True)
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        raise ConfigError(["MCP_DB_PATH: existing state database cannot be read."]) from None
    if version > latest:
        raise ConfigError(["MCP_DB_PATH: database schema version is not supported."])


@asynccontextmanager
async def _build_context(settings: Settings) -> AsyncIterator[AppContext]:
    """Build and close the real client, identity, policy, runner, and database stack.

    Construction performs no ITFlow requests. Resources are registered immediately after
    successful acquisition so later startup failures and close failures still release all
    earlier resources in runner, API, database order.
    """
    from .client import HttpxITFlowApi
    from .compatibility import C15Runner
    from .identity import HttpIdentityProvider, StdioIdentityProvider
    from .policy import DefaultPolicy
    from .runner import OperationRunner
    from .server import current_identity_name
    from .storage import Database

    database = Database(settings.db_path)
    async with AsyncExitStack() as stack:
        try:
            await database.start()
        except RuntimeError as exc:
            message = str(exc)
            if message == "The database is already in use by another instance.":
                raise AppError(ErrorCode.CONFLICT, message) from None
            if message == "Database schema is newer than this application supports.":
                raise AppError(ErrorCode.PRECONDITION_FAILED, message) from None
            raise
        stack.push_async_callback(database.close)

        decrypt_password = getattr(settings, "itflow_decrypt_password", None)
        api = (
            HttpxITFlowApi(settings)
            if decrypt_password is None
            else HttpxITFlowApi(settings, decrypt_password=decrypt_password)
        )
        stack.push_async_callback(api.aclose)

        identities = (
            StdioIdentityProvider(settings)
            if settings.transport == "stdio"
            else HttpIdentityProvider(settings, current_identity_name)
        )
        policy = DefaultPolicy(settings, database)
        operation_runner = OperationRunner(identities, policy, api, database)
        stack.push_async_callback(operation_runner.shutdown)

        yield AppContext(
            settings=settings,
            api=api,
            policy=policy,
            runner=C15Runner(operation_runner, api),
            identities=identities,
        )


def _run(
    settings: Settings,
    *,
    context_factory: ContextFactory | None = None,
    transport_runner: TransportRunner | None = None,
) -> None:
    factory = context_factory or _build_context

    async def serve() -> None:
        tls_context = _load_tls_context(settings)
        async with AsyncExitStack() as stack:
            app = await stack.enter_async_context(factory(settings))
            try:
                if transport_runner is not None:
                    await transport_runner(app, settings)
                    return
                from .server import create_server

                mcp = create_server(app)
                if settings.transport == "stdio":
                    await _run_stdio(mcp, lambda: _exit_stdio_after_signal(stack))
                else:
                    server = _create_http_server(mcp, settings, tls_context=tls_context)
                    with _shutdown_signal_handlers(
                        lambda sig, frame: _stop_server_on_signal(server, sig, frame)
                    ):
                        await server.serve()
            except _StdioSignalStop:
                await _exit_stdio_after_signal(stack)

    asyncio.run(serve())


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    args = _parser().parse_args()
    if args.command == "new-token":
        token = secrets.token_bytes(32).hex()
        output = f"token={token}\nsha256={hashlib.sha256(token.encode()).hexdigest()}\n"
        sys.stdout.write(output)
        return 0
    try:
        settings = load_settings()
    except ConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    if args.command == "check":
        try:
            _check_state(settings)
        except ConfigError as exc:
            sys.stderr.write(f"{exc}\n")
            return 2
        sys.stdout.write("Configuration is valid; ITFlow was not contacted.\n")
        return 0
    try:
        _run(settings)
    except KeyboardInterrupt:
        return 0
    except (AppError, ConfigError) as exc:
        logger.error("Startup or transport failure (%s): %s", type(exc).__name__, exc)
        return 1
    except Exception as exc:
        # Do not log exception text: constructors may include configured secrets.
        logger.error(
            "Startup or transport failure (%s): server operation failed safely.",
            type(exc).__name__,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
