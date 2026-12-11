"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import secrets
import signal
import ssl
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from types import FrameType
from typing import Any

from .config import ConfigError, Settings, load_settings
from .errors import AppError, ErrorCode
from .ports import AppContext

logger = logging.getLogger("miautrix_itflow_mcp")
ContextFactory = Callable[[Settings], AbstractAsyncContextManager[AppContext]]
TransportRunner = Callable[[AppContext, Settings], Awaitable[None]]
HTTP_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 10


class _SignalState:
    def __init__(self) -> None:
        self.received: int | None = None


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


async def _run_stdio(mcp: Any) -> None:
    task = asyncio.create_task(mcp.run_stdio_async())
    state = _SignalState()

    def stop(sig: int, _frame: FrameType | None) -> None:
        state.received = sig
        task.cancel()

    with _shutdown_signal_handlers(stop):
        try:
            await task
        except asyncio.CancelledError:
            if state.received is None:
                raise


def _load_tls_context(settings: Settings) -> ssl.SSLContext | None:
    """Load the configured certificate before the application context is opened."""
    if (settings.tls_cert_file is None) != (settings.tls_key_file is None):
        raise AppError(
            ErrorCode.INVALID_INPUT,
            "MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE must be configured together.",
        )
    if settings.tls_cert_file is None or settings.tls_key_file is None:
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
        host=settings.bind,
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


@asynccontextmanager
async def _build_context(settings: Settings) -> AsyncIterator[AppContext]:
    """Lazy composition boundary for client, identity, policy, runner and storage.

    The phase 1.1 and 1.2 modules are integrated by the coordinator. Keep their imports
    here so config commands and the MCP transport remain independently testable.
    """
    del settings
    raise AppError(
        ErrorCode.UNSUPPORTED,
        "The runtime client, identity, policy, runner, and storage wiring is pending integration.",
    )
    yield  # pragma: no cover - makes this a typed async context manager seam.


def _run(
    settings: Settings,
    *,
    context_factory: ContextFactory | None = None,
    transport_runner: TransportRunner | None = None,
) -> None:
    factory = context_factory or _build_context

    async def serve() -> None:
        tls_context = _load_tls_context(settings)
        async with factory(settings) as app:
            if transport_runner is not None:
                await transport_runner(app, settings)
                return
            from .server import create_server

            mcp = create_server(app)
            if settings.transport == "stdio":
                await _run_stdio(mcp)
            else:
                server = _create_http_server(mcp, settings, tls_context=tls_context)
                with _shutdown_signal_handlers(
                    lambda sig, frame: _stop_server_on_signal(server, sig, frame)
                ):
                    await server.serve()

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
        sys.stdout.write("Configuration is valid.\n")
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
