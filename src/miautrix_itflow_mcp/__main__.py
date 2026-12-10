"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import secrets
import sys


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="miautrix-itflow-mcp")
    parser.add_argument("command", nargs="?", choices=("run", "check", "new-token"), default="run")
    return parser


def _build_context(settings):
    """Lazy integration seam completed when client/policy/runner/storage land."""
    raise RuntimeError("integration wiring requires the phase 1.1 and 1.2 implementations")


def main() -> int:
    args = _parser().parse_args()
    if args.command == "new-token":
        token = secrets.token_bytes(32).hex()
        print(f"token={token}\nsha256={hashlib.sha256(token.encode()).hexdigest()}")
        return 0
    from .config import ConfigError, load_settings

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.command == "check":
        print("Configuration is valid.")
        return 0
    try:
        app = _build_context(settings)
        from .server import create_server, transport_security

        server = create_server(app)
        if settings.transport == "stdio":
            asyncio.run(server.run_stdio_async())
        else:
            asyncio.run(
                server.run_streamable_http_async(
                    host=settings.bind,
                    port=settings.port,
                    streamable_http_path="/mcp",
                    max_request_body_size=1_048_576,
                    transport_security=transport_security(settings),
                )
            )
    except Exception:
        print("Server startup failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
