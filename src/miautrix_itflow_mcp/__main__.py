"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import signal
import sqlite3
import ssl
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
    contextmanager,
)
from pathlib import Path
from types import FrameType
from typing import Any

from . import __version__
from .config import (
    ConfigError,
    Settings,
    load_settings,
)
from .errors import AppError, ErrorCode
from .observability import configure_logging, diagnostic_bundle, resolve_log_format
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


def _environment_for_settings(settings: Settings, environment: Mapping[str, str]) -> dict[str, str]:
    """Materialize already-validated boot-owned values for database revalidation."""
    values = dict(environment)
    values.update(
        {
            "ITFLOW_BASE_URL": settings.itflow_base_url,
            "ITFLOW_HOST_HEADER": settings.itflow_host_header,
            "ITFLOW_TIMEOUT_SECONDS": str(settings.itflow_timeout_seconds),
            "MCP_IDENTITIES_FILE": str(settings.identities_file),
            "MCP_STDIO_IDENTITY": settings.stdio_identity or "",
            "MCP_ALLOWED_CLIENT_IDS": ",".join(map(str, sorted(settings.allowed_client_ids))),
            "MCP_READ_ONLY": str(settings.read_only).lower(),
            "MCP_DB_PATH": str(settings.db_path),
            "MCP_TRANSPORT": settings.transport,
            "MCP_BIND": settings.bind,
            "MCP_PORT": str(settings.port),
            "MCP_ALLOWED_HOSTS": ",".join(settings.allowed_hosts),
            "MCP_ALLOWED_ORIGINS": ",".join(settings.allowed_origins),
            "MCP_ALLOWED_SOURCES": ",".join(map(str, settings.allowed_sources)),
            "MCP_GUI_ENABLED": str(settings.gui_enabled).lower(),
        }
    )
    if settings.allowed_project_ids is not None:
        values["MCP_ALLOWED_PROJECT_IDS"] = ",".join(map(str, sorted(settings.allowed_project_ids)))
    else:
        values.pop("MCP_ALLOWED_PROJECT_IDS", None)
    if settings.itflow_ca_file is not None:
        values["ITFLOW_CA_FILE"] = str(settings.itflow_ca_file)
    if settings.itflow_approver_user_id is not None:
        values["ITFLOW_APPROVER_USER_ID"] = str(settings.itflow_approver_user_id)
    if settings.itflow_status_map:
        values["ITFLOW_STATUS_MAP"] = ",".join(
            f"{name}={status}" for name, status in settings.itflow_status_map.items()
        )
    if settings.tls_cert_file is not None and settings.tls_key_file is not None:
        values["MCP_TLS_CERT_FILE"] = str(settings.tls_cert_file)
        values["MCP_TLS_KEY_FILE"] = str(settings.tls_key_file)
    return values


def _settings_from_database() -> Settings:
    """Load active database-owned connection values after migration."""
    database_path = os.environ.get("MCP_DB_PATH")
    if not database_path:
        raise ConfigError(["MCP_DB_PATH: required to load migrated settings."])
    try:
        connection = sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            settings_rows = connection.execute(
                "SELECT key,value_json FROM mcp_settings WHERE key IN "
                "('legacy_import_complete','itflow_base_url','itflow_host_header')"
            ).fetchall()
            secret_row = connection.execute(
                "SELECT algorithm,version,key_id,nonce,ciphertext FROM mcp_secrets "
                "WHERE key='itflow_api_key' AND identity_name IS NULL"
            ).fetchone()
            identity_rows = connection.execute(
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,ticket_ids_json "
                "FROM identities WHERE enabled=1 ORDER BY name"
            ).fetchall()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        raise ConfigError(["MCP_DB_PATH: migrated settings could not be read."]) from None
    try:
        stored = {str(key): json.loads(value) for key, value in settings_rows}
    except (TypeError, ValueError):
        raise ConfigError(["MCP_DB_PATH: migrated connection settings are invalid."]) from None
    if stored.get("legacy_import_complete") is None:
        raise ConfigError(["MCP_IDENTITIES_FILE: one-way import is incomplete."])
    if not isinstance(stored.get("itflow_base_url"), str) or not isinstance(
        stored.get("itflow_host_header"), str
    ):
        raise ConfigError(["MCP_DB_PATH: migrated connection settings are invalid."])
    if secret_row is None:
        raise ConfigError(["MCP_SECRET_KEY: encrypted API key is missing from SQLite."])
    from .storage.admin import decrypt_secret, secret_key_from_environment

    master_key = secret_key_from_environment(os.environ.get("MCP_SECRET_KEY"))
    api_key = decrypt_secret(master_key, "itflow_api_key", "primary", tuple(secret_row))
    environment = _environment_for_bootstrap(os.environ, stored, api_key)
    identity_value = environment.get("MCP_IDENTITIES_FILE")
    if not identity_value:
        raise ConfigError(["MCP_IDENTITIES_FILE: required to load migrated identities."])
    identity_path = Path(identity_value)
    if identity_path.is_file():
        return load_settings(environment)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".toml",
            prefix="mcp-identities-",
            dir=Path(database_path).parent,
            delete=False,
        ) as identity_file:
            temporary_path = Path(identity_file.name)
            for row in identity_rows:
                identity_file.write("[[identity]]\n")
                identity_file.write(f"name = {json.dumps(row[0])}\n")
                identity_file.write(f"role = {json.dumps(row[1])}\n")
                identity_file.write(f"token_sha256 = {json.dumps(row[2])}\n")
                identity_file.write(f"client_ids = {row[3]}\n")
                if row[4] is not None:
                    identity_file.write(f"project_ids = {row[4]}\n")
                if row[5] is not None:
                    identity_file.write(f"ticket_ids = {row[5]}\n")
                identity_file.write("\n")
        os.chmod(temporary_path, 0o600)
        environment["MCP_IDENTITIES_FILE"] = str(temporary_path)
        return load_settings(environment)
    except OSError:
        raise ConfigError(
            ["MCP_IDENTITIES_FILE: migrated identities could not be loaded."]
        ) from None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _legacy_import_complete(database_path: str) -> bool:
    """Return whether SQLite records a fully verified legacy import."""
    try:
        uri = f"{Path(database_path).resolve().as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            row = connection.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_complete'"
            ).fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return False
    return row is not None and row[0] == "true"


def _environment_for_bootstrap(
    environment: Mapping[str, str], settings: Mapping[str, object], api_key: str
) -> dict[str, str]:
    values = {key: value.strip() for key, value in environment.items()}
    values.pop("ITFLOW_API_KEY_FILE", None)
    identity_path = values.get("MCP_IDENTITIES_FILE")
    if identity_path and not Path(identity_path).is_file():
        migrated_identity_path = Path(f"{identity_path}.migrated")
        if migrated_identity_path.is_file():
            values["MCP_IDENTITIES_FILE"] = str(migrated_identity_path)
    values["ITFLOW_API_KEY"] = api_key
    for env_name, db_name in (
        ("ITFLOW_BASE_URL", "itflow_base_url"),
        ("ITFLOW_HOST_HEADER", "itflow_host_header"),
    ):
        value = settings.get(db_name)
        if isinstance(value, str):
            values[env_name] = value
    return values


def _file_checks(environment: Mapping[str, str]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    if value := environment.get("ITFLOW_CA_FILE"):
        checks["ITFLOW_CA_FILE"] = Path(value).is_file()
    if value := environment.get("MCP_DB_PATH"):
        checks["MCP_DB_PATH"] = Path(value).resolve().parent.is_dir()
    if value := environment.get("MCP_TLS_CERT_FILE"):
        try:
            Path(value).read_bytes()
            checks["MCP_TLS_CERT_FILE"] = True
        except OSError:
            checks["MCP_TLS_CERT_FILE"] = False
    if value := environment.get("MCP_TLS_KEY_FILE"):
        try:
            path = Path(value)
            checks["MCP_TLS_KEY_FILE:permissions"] = not (
                os.name == "posix" and path.stat().st_mode & 0o077
            )
            path.read_bytes()
            checks["MCP_TLS_KEY_FILE"] = True
        except OSError:
            checks["MCP_TLS_KEY_FILE"] = False
    return checks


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
    runtime: Any | None = None,
    admin_storage: Any | None = None,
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

    if admin_storage is not None:
        http_app = create_http_app(mcp, settings, runtime, admin_storage)
    elif runtime is not None:
        http_app = create_http_app(mcp, settings, runtime)
    else:
        http_app = create_http_app(mcp, settings)

    config = uvicorn.Config(
        http_app,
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


def _read_schema_facts(database_path: str | None) -> dict[str, Any]:
    """Counts and table names from the operations database, read-only and best effort.

    Opened ``mode=ro`` so producing a bundle can never be the thing that changes state,
    and every failure answers ``{}`` rather than raising: a bundle that will not build
    because the database is the broken part is a bundle that is useless exactly when it
    is needed.
    """
    if not database_path or not Path(database_path).is_file():
        return {}
    try:
        connection = sqlite3.connect(f"{Path(database_path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        tables = sorted(
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )

        def count(table: str) -> int | None:
            if table not in tables:
                return None
            return int(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608

        def extreme(function: str) -> str | None:
            if "audit" not in tables:
                return None
            value = connection.execute(f"SELECT {function}(timestamp) FROM audit").fetchone()[0]  # noqa: S608
            return str(value) if value is not None else None

        return {
            "user_version": int(connection.execute("PRAGMA user_version").fetchone()[0]),
            "tables": tables,
            "audit_rows": count("audit"),
            "admin_audit_rows": count("admin_audit"),
            "operations_rows": count("operations"),
            "oldest_audit_at": extreme("min"),
            "newest_audit_at": extreme("max"),
        }
    except sqlite3.Error:
        return {}
    finally:
        connection.close()


def _write_diagnostics(settings: Settings | None) -> None:
    """Print the bundle to stdout, as one JSON document.

    stdout and not stderr even when the settings failed to load: the bundle is the
    artefact somebody redirects to a file, and the reason the settings failed is already
    on stderr. Keeping them on separate streams is what lets ``> bundle.json`` produce a
    usable file in both cases.
    """
    sys.stdout.write(json.dumps(_diagnostics(settings), indent=2, sort_keys=True) + "\n")


def _diagnostics(settings: Settings | None) -> dict[str, Any]:
    """The diagnostic bundle, from the command line."""
    database_path = str(settings.db_path) if settings else os.environ.get("MCP_DB_PATH")
    return diagnostic_bundle(
        settings,
        _read_schema_facts(database_path),
        log_format=resolve_log_format(os.environ.get("MCP_LOG_FORMAT")),
        version=__version__,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="miautrix-itflow-mcp")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("run", "check", "diagnostics", "new-token", "admin-create", "rotate-secret-key"),
        default="run",
    )
    parser.add_argument("username", nargs="?")
    parser.add_argument("email", nargs="?")
    return parser


def _create_admin_from_stdin(username: str, email: str) -> None:
    """Provision an administrator after migration without exposing its password."""
    from .panel import password_hash
    from .storage import Database
    from .storage.admin import AdminStorage, secret_key_from_environment

    database_path = os.environ.get("MCP_DB_PATH")
    if not database_path:
        raise ConfigError(["MCP_DB_PATH: required."])
    path = Path(database_path)
    if not path.is_file():
        raise ConfigError(["MCP_DB_PATH: administration migration is not applied."])
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            connection.close()
    except sqlite3.Error:
        raise ConfigError(["MCP_DB_PATH: administration migration is not applied."]) from None
    if version < 5 or not {"admin_users", "admin_audit"}.issubset(tables):
        raise ConfigError(["MCP_DB_PATH: administration migration is not applied."])
    secret_key = secret_key_from_environment(os.environ.get("MCP_SECRET_KEY"))
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        second = getpass.getpass("Confirm password: ")
        if not hmac.compare_digest(first.encode(), second.encode()):
            raise ValueError("Passwords do not match.")
        password = first
    else:
        line = sys.stdin.readline(4098)
        if len(line) > 4096 or not line:
            raise ValueError("Password input is invalid.")
        password = line.rstrip("\r\n")
    encoded = password_hash(password)

    async def create() -> None:
        await database.start()
        try:
            await AdminStorage(database, secret_key).create_admin(username, email, encoded)
        finally:
            await database.close()

    database = Database(path)
    asyncio.run(create())


def _rotate_secret_key_from_environment(new_value: str) -> int:
    """Rotate encrypted administration secrets without printing either key."""
    from .storage import Database
    from .storage.admin import AdminStorage, secret_key_from_environment

    database_path = os.environ.get("MCP_DB_PATH")
    if not database_path:
        raise ConfigError(["MCP_DB_PATH: required."])
    old_key = secret_key_from_environment(os.environ.get("MCP_SECRET_KEY"))
    new_key = secret_key_from_environment(new_value)
    database = Database(Path(database_path))

    async def rotate() -> int:
        await database.start()
        try:
            return await AdminStorage(database, old_key).rotate_secret_key(new_key)
        finally:
            await database.close()

    return asyncio.run(rotate())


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
    from .compatibility import C15Runner
    from .identity import HttpIdentityProvider, StdioIdentityProvider
    from .policy import DefaultPolicy
    from .runner import OperationRunner
    from .runtime import RuntimeITFlowApi, RuntimeSnapshot
    from .server import current_identity_name
    from .storage import Database
    from .storage.admin import AdminStorage, secret_key_from_environment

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

        active_settings = settings
        admin: AdminStorage | None = None
        identities_file = getattr(settings, "identities_file", None)
        identities_file_exists = isinstance(identities_file, Path) and identities_file.is_file()
        try:
            import_state = await database.admin_read(
                lambda db: db.execute(
                    "SELECT key FROM mcp_settings WHERE key IN "
                    "('legacy_import_complete','legacy_import_staged') "
                    "ORDER BY CASE key WHEN 'legacy_import_complete' THEN 0 ELSE 1 END LIMIT 1"
                ).fetchone()
            )
        except sqlite3.Error:
            import_state = None
        if (
            identities_file_exists
            or import_state is not None
            or getattr(settings, "gui_enabled", False)
        ):
            secret_key = secret_key_from_environment(os.environ.get("MCP_SECRET_KEY"))
            admin = AdminStorage(database, secret_key)
            if identities_file_exists and isinstance(identities_file, Path):
                api_key_path = os.environ.get("ITFLOW_API_KEY_FILE")
                await admin.import_legacy(
                    settings,
                    identities_file,
                    Path(api_key_path) if api_key_path else None,
                )
            elif import_state is not None and import_state[0] == "legacy_import_staged":
                if not isinstance(identities_file, Path):
                    raise ConfigError(["MCP_IDENTITIES_FILE: required for import recovery."])
                api_key_path = os.environ.get("ITFLOW_API_KEY_FILE")
                await admin.resume_import(
                    identities_file, Path(api_key_path) if api_key_path else None
                )
            if identities_file_exists or import_state is not None:
                active_settings, identity_api_keys = await admin.runtime_generation(
                    settings, _environment_for_settings(settings, os.environ)
                )
            else:
                identity_api_keys = {}
        else:
            identity_api_keys = {}
        runtime = RuntimeSnapshot(active_settings, identity_api_keys)
        stack.push_async_callback(runtime.close)
        if admin is not None:
            admin.snapshot = runtime
            admin.boot_settings = settings
            admin.boot_environment = _environment_for_settings(settings, os.environ)

        api = RuntimeITFlowApi(runtime)

        identities = (
            StdioIdentityProvider(runtime)
            if active_settings.transport == "stdio"
            else HttpIdentityProvider(runtime, current_identity_name)
        )
        policy = DefaultPolicy(runtime, database)
        operation_runner = OperationRunner(identities, policy, api, database, runtime=runtime)
        stack.push_async_callback(operation_runner.shutdown)

        yield AppContext(
            settings=active_settings,
            api=api,
            policy=policy,
            runner=C15Runner(operation_runner, api),
            identities=identities,
            runtime=runtime,
            admin_storage=admin,
            database=database,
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
                    runtime = getattr(app, "runtime", None)
                    admin_storage = getattr(app, "admin_storage", None)
                    server_settings = getattr(app, "settings", settings)
                    if runtime is None and admin_storage is None:
                        server = _create_http_server(mcp, server_settings, tls_context=tls_context)
                    elif runtime is None:
                        server = _create_http_server(
                            mcp,
                            server_settings,
                            tls_context=tls_context,
                            admin_storage=admin_storage,
                        )
                    elif admin_storage is None:
                        server = _create_http_server(
                            mcp, server_settings, tls_context=tls_context, runtime=runtime
                        )
                    else:
                        server = _create_http_server(
                            mcp,
                            server_settings,
                            tls_context=tls_context,
                            runtime=runtime,
                            admin_storage=admin_storage,
                        )
                    with _shutdown_signal_handlers(
                        lambda sig, frame: _stop_server_on_signal(server, sig, frame)
                    ):
                        await server.serve()
            except _StdioSignalStop:
                await _exit_stdio_after_signal(stack)

    asyncio.run(serve())


def main() -> int:
    # 1.12. Read straight from the environment, before anything else: settings live in
    # SQLite since 1.5 and can fail to load, and that failure is precisely what an
    # operator needs the log to explain. An unrecognised value falls back to text rather
    # than refusing to start; the configuration validator reports the typo.
    configure_logging(
        stream=sys.stderr,
        log_format=resolve_log_format(os.environ.get("MCP_LOG_FORMAT")),
        level=logging.INFO,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    args = _parser().parse_args()
    if args.command == "new-token":
        token = secrets.token_bytes(32).hex()
        output = f"token={token}\nsha256={hashlib.sha256(token.encode()).hexdigest()}\n"
        sys.stdout.write(output)
        return 0
    if args.command == "admin-create":
        if not args.username or not args.email:
            sys.stderr.write("Usage: miautrix-itflow-mcp admin-create USERNAME EMAIL\n")
            return 2
        try:
            _create_admin_from_stdin(args.username, args.email)
        except ValueError as exc:
            safe_messages = {
                "Administrator already exists.": "Administrator already exists.",
                "Invalid administrator details.": "Administrator details are invalid.",
                "Password input is invalid.": "Password input is invalid.",
                "Passwords do not match.": "The two password entries did not match.",
                "Password must contain at least 16 characters.": (
                    "The password does not meet the minimum length requirement."
                ),
            }
            message = safe_messages.get(str(exc), "Administrator could not be created safely.")
            sys.stderr.write(f"{message}\n")
            return 2
        except (ConfigError, OSError, RuntimeError, sqlite3.Error) as exc:
            # ERR-062: one process per database is a deliberate design choice, so
            # admin-create cannot open a database the running service already holds.
            # Saying only "could not be created safely" costs the one person who is
            # allowed to run this an afternoon, and denies an attacker nothing: the
            # command already requires root on the machine.
            if (
                isinstance(exc, RuntimeError)
                and str(exc) == "The database is already in use by another instance."
            ):
                sys.stderr.write(
                    "The service is holding the database, so no administrator can be "
                    "created while it runs.\n"
                    "Stop it, create the administrator, and start it again:\n"
                    "  systemctl stop miautrix-itflow-mcp.service\n"
                    "  <this command>\n"
                    "  systemctl start miautrix-itflow-mcp.service\n"
                )
                return 2
            sys.stderr.write(
                f"{exc}\n"
                if isinstance(exc, ConfigError)
                else "Administrator could not be created safely.\n"
            )
            return 2
        sys.stdout.write("Administrator created.\n")
        return 0
    if args.command == "rotate-secret-key":
        if not args.username:
            sys.stderr.write("Usage: miautrix-itflow-mcp rotate-secret-key NEW_KEY_BASE64\n")
            return 2
        try:
            count = _rotate_secret_key_from_environment(args.username)
        except (ConfigError, OSError, RuntimeError, sqlite3.Error):
            sys.stderr.write("Secret key rotation failed safely.\n")
            return 2
        sys.stdout.write(f"Secret key rotated; {count} secret(s) re-encrypted.\n")
        return 0
    try:
        settings = load_settings()
    except ConfigError as exc:
        database_path = os.environ.get("MCP_DB_PATH")
        migrated_sources = bool(database_path and _legacy_import_complete(database_path))
        if not migrated_sources:
            # 1.12. A configuration that will not load is one of the main reasons
            # somebody wants a bundle, so ``diagnostics`` still answers here, with the
            # settings half of the bundle empty and the problem on stderr where it
            # belongs. Every other command still refuses, because every other command
            # needs the settings to do anything at all.
            sys.stderr.write(f"{exc}\n")
            if args.command == "diagnostics":
                _write_diagnostics(None)
            return 2
        try:
            settings = _settings_from_database()
        except (ConfigError, RuntimeError, sqlite3.Error) as database_error:
            # Do not print exception strings that might contain configured material.
            logger.error(
                "Database configuration could not be loaded safely (%s).",
                type(database_error).__name__,
            )
            if args.command == "diagnostics":
                _write_diagnostics(None)
            return 2
    if args.command == "diagnostics":
        # The same bundle the panel serves, for a server whose panel is off or whose HTTP
        # listener is down -- a large share of the moments one is wanted.
        _write_diagnostics(settings)
        return 0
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
