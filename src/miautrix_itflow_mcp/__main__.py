"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from .config import ConfigError, Settings, load_settings
from .errors import AppError, ErrorCode
from .ports import AppContext

logger = logging.getLogger("miautrix_itflow_mcp")
ContextFactory = Callable[[Settings], AbstractAsyncContextManager[AppContext]]
TransportRunner = Callable[[AppContext, Settings], Awaitable[None]]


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
        async with factory(settings) as app:
            if transport_runner is not None:
                await transport_runner(app, settings)
                return
            from .server import create_http_app, create_server

            mcp = create_server(app)
            if settings.transport == "stdio":
                await mcp.run_stdio_async()
            else:
                import uvicorn

                server = uvicorn.Server(
                    uvicorn.Config(
                        create_http_app(mcp, settings),
                        host=settings.bind,
                        port=settings.port,
                        log_level="info",
                    )
                )
                await server.serve()

    asyncio.run(serve())


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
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
