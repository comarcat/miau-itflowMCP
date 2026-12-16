"""Configuration loading and validation (frozen contract).

``load_settings`` reads the environment variables of ARCHITECTURE.md section 7 from a
mapping (default ``os.environ``) and the TOML identities file, and returns immutable
objects. Every problem found is reported at once in a single ``ConfigError``. Messages
name variables and rules, never values, so a secret cannot leak through an error.
Secrets and token hashes are excluded from ``repr``.

Binding policy: ``MCP_BIND`` is loopback (default) or one specific private address
(RFC 1918 IPv4, or IPv6 ULA ``fc00::/7``). A non-loopback bind additionally requires
``MCP_TLS_CERT_FILE`` and ``MCP_TLS_KEY_FILE`` and an explicit ``MCP_ALLOWED_HOSTS`` whose
host parts contain no wildcard, so a bearer token never crosses the network in clear text.
The check is the same for every transport (fail closed): a non-loopback bind is rejected
without TLS and explicit hosts even under stdio, where it is otherwise unused.

A non-loopback bind also requires a non-empty ``MCP_ALLOWED_SOURCES``: the networks the
server accepts connections from (checked by the server against the real peer address;
loopback and the bind address itself are always accepted). Only private or loopback
ranges are valid, never wider than /16 (IPv4) or /48 (IPv6).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import threading
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from .models import Identity, Role, ToolName
from .observability import LOG_FORMATS

DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
FORBIDDEN_STATUS_IDS = frozenset({4, 5})
"""ITFlow ticket status IDs 4 (Resolved) and 5 (Closed): they can notify clients by SMS."""
KNOWN_STATUS_KEYS = frozenset({"blocked"})
"""Semantic status names accepted in ``ITFLOW_STATUS_MAP``."""

KNOWN_VARIABLES = frozenset(
    {
        "ITFLOW_BASE_URL",
        "ITFLOW_HOST_HEADER",
        "ITFLOW_API_KEY_FILE",
        "ITFLOW_API_KEY",
        "ITFLOW_DECRYPT_PASSWORD_FILE",
        "ITFLOW_DECRYPT_PASSWORD",
        "ITFLOW_CA_FILE",
        "ITFLOW_TIMEOUT_SECONDS",
        "ITFLOW_APPROVER_USER_ID",
        "ITFLOW_STATUS_MAP",
        "MCP_IDENTITIES_FILE",
        "MCP_STDIO_IDENTITY",
        "MCP_ALLOWED_CLIENT_IDS",
        "MCP_ALLOWED_PROJECT_IDS",
        "MCP_READ_ONLY",
        "MCP_DB_PATH",
        "MCP_TRANSPORT",
        "MCP_BIND",
        "MCP_PORT",
        "MCP_ALLOWED_HOSTS",
        "MCP_ALLOWED_ORIGINS",
        "MCP_ALLOWED_SOURCES",
        "MCP_TLS_CERT_FILE",
        "MCP_TLS_KEY_FILE",
        "MCP_GUI_ENABLED",
        "MCP_SECRET_KEY",
        "MCP_LOG_FORMAT",
    }
)

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_KEY_RE = re.compile(r"^[\x21-\x7e]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-\[\]:*]+$")
_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:*]+$")
_STATUS_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_AGENT_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_IDENTITY_KEYS = frozenset(
    {
        "name",
        "role",
        "token_sha256",
        "client_ids",
        "project_ids",
        "ticket_ids",
        "agent_id",
        "expires_at",
        "allowed_tools",
        "denied_tools",
        "allowed_credential_scopes",
    }
)


class ConfigError(Exception):
    """Invalid configuration. ``problems`` lists every problem; no secret value is in them."""

    def __init__(self, problems: list[str] | tuple[str, ...]) -> None:
        self.problems: tuple[str, ...] = tuple(problems)
        lines = "\n".join(f"- {p}" for p in self.problems)
        super().__init__(f"Invalid configuration ({len(self.problems)} problem(s)):\n{lines}")


class Secret:
    """Holds a secret string. ``repr`` and ``str`` are masked; use ``reveal()``."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the secret value. Call it only where it is actually sent."""
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__

    def __bool__(self) -> bool:
        return bool(self._value)

    def __reduce__(self) -> Any:
        raise TypeError("Secret cannot be pickled")


DEFAULT_TOKEN_DAYS = 90
"""Days a freshly minted bearer token lasts when the operator names no other term.

The owner set this: ninety days by default, the operator may choose more or less, and
"never" is a deliberate, warned-about choice rather than the path of least resistance.
"""

MAX_TOKEN_DAYS = 3650
"""Upper bound on a chosen term. Past ten years a number is a typo, not an intention."""


def expiry_from_days(days: int | None) -> str | None:
    """Turn a term in days into the stored instant, or None for a token that never expires.

    None is not "unset" here: it is the recorded decision that this token has no deadline,
    which is why the panel makes the operator confirm a warning before it can send one.
    """
    if days is None:
        return None
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


def hash_token(token: str) -> str:
    """Return the lowercase hexadecimal SHA-256 of a bearer token (what the file stores)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class TokenCredential:
    """Authentication record: binds an identity name to the hash of its bearer token.

    Kept apart from ``Identity`` so identities can travel through the code without the
    hash. ``token_sha256`` is lowercase hex and excluded from ``repr``. Compare presented
    tokens with ``hmac.compare_digest(hash_token(token), credential.token_sha256)``.
    """

    identity_name: str
    token_sha256: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated, immutable server settings."""

    itflow_base_url: str
    """Without trailing slash; ``https`` or ``http`` on loopback only."""
    itflow_api_key: Secret
    itflow_ca_file: Path | None
    itflow_timeout_seconds: float
    itflow_approver_user_id: int | None
    itflow_status_map: Mapping[str, int]
    """Semantic status name to ITFlow status ID; never contains 4 or 5. May be empty."""
    identities_file: Path
    stdio_identity: str | None
    allowed_client_ids: frozenset[int]
    """Global allowlist; ``0`` is internal. Never empty."""
    allowed_project_ids: frozenset[int] | None
    """Global project allowlist, or None. Applies to projects and project tickets, and to
    tickets without a project (ARCHITECTURE.md section 6, point 2)."""
    read_only: bool
    db_path: Path
    transport: Literal["stdio", "http"]
    bind: str
    """Loopback address, or one specific private address (RFC 1918 IPv4 or IPv6 ULA); the
    latter only with TLS, explicit ``allowed_hosts`` and ``allowed_sources``. Stored without
    brackets."""
    port: int
    allowed_hosts: tuple[str, ...]
    """Host patterns. Explicit, without a wildcard host part, when ``bind`` is not loopback."""
    allowed_origins: tuple[str, ...]
    identities: tuple[Identity, ...]
    """Never empty; names are unique."""
    credentials: tuple[TokenCredential, ...] = field(repr=False)
    """One per identity, in the same order; hashes are unique."""
    tls_cert_file: Path | None = None
    """TLS certificate chain (PEM). Set together with ``tls_key_file``, or both None."""
    tls_key_file: Path | None = None
    """TLS private key (PEM); on POSIX it has no permissions for group or others."""
    allowed_sources: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    """Source networks allowed to connect: strict, private or loopback only, at least /16
    (IPv4) or /48 (IPv6). Non-empty when ``bind`` is not loopback. The server also always
    accepts loopback and ``bind`` itself."""
    itflow_host_header: str = ""
    """Host header Apache uses to select the ITFlow virtual host."""
    gui_enabled: bool = False
    itflow_decrypt_password: Secret | None = None

    def identity_named(self, name: str) -> Identity | None:
        """Return the identity called ``name``, if any."""
        return next((i for i in self.identities if i.name == name), None)


class SettingsSnapshot:
    """Atomically publish complete immutable settings generations to runtime consumers."""

    def __init__(self, settings: Settings) -> None:
        self._lock = threading.Lock()
        self._settings = settings
        self._generation = 0

    def current(self) -> Settings:
        with self._lock:
            return self._settings

    def replace(self, settings: Settings) -> int:
        with self._lock:
            self._settings = settings
            self._generation += 1
            return self._generation


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
        return (
            address.version == 4 and address in ipaddress.ip_network("127.0.0.0/8")
        ) or address == ipaddress.ip_address("::1")
    except ValueError:
        return False


_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_private_bind(host: str) -> bool:
    """True for one specific RFC 1918 IPv4 or IPv6 ULA address (not ``is_private``)."""
    if "%" in host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return any(address in net for net in _PRIVATE_NETWORKS if net.version == address.version)


_LOOPBACK_NETWORKS = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))
_MIN_SOURCE_PREFIX = {4: 16, 6: 48}


def _parse_source(item: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    """Parse one strict private or loopback source network that is not too wide."""
    try:
        network = ipaddress.ip_network(item, strict=True)
    except ValueError:
        return None
    allowed = (*_PRIVATE_NETWORKS, *_LOOPBACK_NETWORKS)
    if not any(
        net.version == network.version and network.subnet_of(net)  # type: ignore[arg-type]
        for net in allowed
    ):
        return None
    loopback = any(
        net.version == network.version and network.subnet_of(net)  # type: ignore[arg-type]
        for net in _LOOPBACK_NETWORKS
    )
    if not loopback and network.prefixlen < _MIN_SOURCE_PREFIX[network.version]:
        return None
    return network


def _host_part(pattern: str) -> str:
    if pattern.startswith("["):
        return pattern[: pattern.find("]") + 1] or pattern
    return pattern.rsplit(":", 1)[0] if pattern.count(":") == 1 else pattern


class _Problems:
    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, text: str) -> None:
        self.items.append(text)


def _id_list(raw: str, *, minimum: int) -> list[int] | None:
    values: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part.isascii() or not part.isdecimal() or int(part) < minimum:
            return None
        values.append(int(part))
    return values


def _parse_bool(raw: str) -> bool | None:
    value = raw.strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    return None


def _csv(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


def validate_identity_mapping(
    document: Mapping[str, object],
) -> tuple[tuple[Identity, ...], tuple[TokenCredential, ...], tuple[str, ...]]:
    """Validate parsed identity data without reading files or process state.

    In each identity ``project_ids`` and ``ticket_ids`` form a union (section 6, point 3):
    both absent means no extra restriction; otherwise either one grants access. An
    executor must have at least one non-empty.
    """
    problems = _Problems()

    for key in document:
        if key != "identity":
            problems.add("Identities file: only [[identity]] tables are allowed.")
            break
    entries = document.get("identity")
    if not isinstance(entries, list) or not entries:
        problems.add("Identities file: at least one [[identity]] table is required.")
        return (), (), tuple(problems.items)

    identities: list[Identity] = []
    credentials: list[TokenCredential] = []
    names: set[str] = set()
    hashes: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        label = f"Identity #{index}"
        if not isinstance(entry, dict):
            problems.add(f"{label}: must be a table.")
            continue
        if set(entry) - _IDENTITY_KEYS:
            problems.add(f"{label}: contains unknown keys.")
        ok = True

        name = entry.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            problems.add(f"{label}: 'name' is missing or invalid (letters, digits, . _ -).")
            ok = False
        elif name in names:
            problems.add(f"{label}: duplicate identity name.")
            ok = False
        else:
            names.add(name)

        role: Role | None = None
        try:
            role = Role(str(entry.get("role")))
        except ValueError:
            problems.add(f"{label}: 'role' is missing or unknown.")
            ok = False

        token_hash = entry.get("token_sha256")
        if not isinstance(token_hash, str) or not _SHA256_RE.match(token_hash):
            problems.add(f"{label}: 'token_sha256' must be 64 hexadecimal characters.")
            ok = False
        elif token_hash.lower() in hashes:
            problems.add(f"{label}: duplicate token hash.")
            ok = False
        else:
            hashes.add(token_hash.lower())

        agent_id = entry.get("agent_id")
        if agent_id is not None and (
            not isinstance(agent_id, str) or not _AGENT_ID_RE.match(agent_id)
        ):
            problems.add(f"{label}: 'agent_id' must be 32 hexadecimal characters.")
            ok = False

        expires_at = entry.get("expires_at")
        if expires_at is not None:
            if not isinstance(expires_at, str):
                problems.add(f"{label}: 'expires_at' must be an ISO-8601 instant.")
                ok = False
            else:
                try:
                    datetime.fromisoformat(expires_at)
                except ValueError:
                    problems.add(f"{label}: 'expires_at' must be an ISO-8601 instant.")
                    ok = False

        tool_sets: dict[str, frozenset[ToolName] | None] = {}
        for key in ("allowed_tools", "denied_tools"):
            raw_tools = entry.get(key)
            if raw_tools is None:
                tool_sets[key] = None
                continue
            if not isinstance(raw_tools, (list, tuple)) or not all(
                isinstance(item, str) for item in raw_tools
            ):
                problems.add(f"{label}: '{key}' must be a list of tool names.")
                ok = False
                tool_sets[key] = None
                continue
            unknown = sorted({str(item) for item in raw_tools} - {tool.value for tool in ToolName})
            if unknown:
                # Fail loudly rather than ignore a name nobody recognises. A typo in an
                # allowlist silently widens it back to the role, and a typo in a denial
                # silently stops denying: both look like the rule is working.
                problems.add(f"{label}: '{key}' names unknown tools: {', '.join(unknown)}.")
                ok = False
                tool_sets[key] = None
                continue
            tool_sets[key] = frozenset(ToolName(str(item)) for item in raw_tools)
        sets: dict[str, frozenset[int] | None] = {}
        for key, minimum, required in (
            ("client_ids", 0, True),
            ("project_ids", 1, False),
            ("ticket_ids", 1, False),
        ):
            raw = entry.get(key)
            if raw is None:
                if required:
                    problems.add(f"{label}: 'client_ids' is required.")
                    ok = False
                sets[key] = None
            elif (
                not isinstance(raw, list)
                or any(not isinstance(v, int) or isinstance(v, bool) or v < minimum for v in raw)
                or (required and not raw)
            ):
                problems.add(f"{label}: '{key}' must be a list of integers >= {minimum}.")
                ok = False
                sets[key] = None
            else:
                sets[key] = frozenset(raw)

        raw_credential_scopes = entry.get("allowed_credential_scopes", [])
        credential_scopes: frozenset[tuple[int, int]] = frozenset()
        if not isinstance(raw_credential_scopes, list) or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(not isinstance(value, int) or isinstance(value, bool) for value in pair)
            or pair[0] < 0
            or pair[1] <= 0
            for pair in raw_credential_scopes
        ):
            problems.add(
                f"{label}: 'allowed_credential_scopes' must contain "
                "(client ID, credential ID) pairs."
            )
            ok = False
        else:
            credential_scopes = frozenset((pair[0], pair[1]) for pair in raw_credential_scopes)

        if role is Role.EXECUTOR and not (sets.get("ticket_ids") or sets.get("project_ids")):
            problems.add(f"{label}: an executor needs non-empty 'ticket_ids' or 'project_ids'.")
            ok = False

        if ok and role is not None and isinstance(name, str) and isinstance(token_hash, str):
            client_ids = sets["client_ids"]
            assert client_ids is not None  # noqa: S101  # checked above
            identities.append(
                Identity(
                    name=name,
                    role=role,
                    client_ids=client_ids,
                    project_ids=sets["project_ids"],
                    ticket_ids=sets["ticket_ids"],
                    agent_id=None if agent_id is None else str(agent_id).lower(),
                    expires_at=None if expires_at is None else str(expires_at),
                    allowed_tools=tool_sets["allowed_tools"],
                    denied_tools=tool_sets["denied_tools"] or frozenset(),
                    allowed_credential_scopes=credential_scopes,
                )
            )
            credentials.append(TokenCredential(name, token_hash.lower()))
    return tuple(identities), tuple(credentials), tuple(problems.items)


def _read_identity_mapping(path: Path) -> tuple[Mapping[str, object] | None, str | None]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None, "MCP_IDENTITIES_FILE: the file cannot be read."
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None, "MCP_IDENTITIES_FILE: the file is not valid UTF-8 TOML."
    return document, None


def _read_key_file(
    path: Path, problems: _Problems, variable: str = "ITFLOW_API_KEY_FILE"
) -> str | None:
    try:
        if os.name == "posix" and path.stat().st_mode & 0o077:
            problems.add(f"{variable}: permissions must be 0600 or stricter.")
            return None
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        problems.add(f"{variable}: the file cannot be read.")
        return None


def validate_settings_mapping(
    values: Mapping[str, str],
    identity_document: Mapping[str, object] | None,
    api_key_value: str | None,
    file_checks: Mapping[str, bool],
    *,
    identity_file_problem: str | None = None,
    api_key_file_problem: str | None = None,
) -> Settings:
    """Validate already-parsed settings and identity mappings without I/O or process state."""
    return _validate_settings(
        values,
        identity_document,
        api_key_value,
        file_checks,
        identity_file_problem,
        api_key_file_problem,
    )


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read boot inputs, then delegate all rules to the pure mapping validator."""
    source = os.environ if env is None else env
    values = {k: v.strip() for k, v in source.items() if v is not None and v.strip() != ""}
    identity_document: Mapping[str, object] | None = None
    identity_file_problem: str | None = None
    identity_path = values.get("MCP_IDENTITIES_FILE")
    if identity_path is not None:
        loaded, identity_file_problem = _read_identity_mapping(Path(identity_path))
        if loaded is not None:
            identity_document = loaded
        elif values.get("MCP_DB_PATH") and Path(str(identity_path) + ".migrated").is_file():
            identity_document = _read_migrated_identity_mapping(Path(values["MCP_DB_PATH"]))
            if identity_document is not None:
                identity_file_problem = None
    api_key_value: str | None = None
    api_key_file_problem: str | None = None
    key_path = values.get("ITFLOW_API_KEY_FILE")
    if key_path is not None and not values.get("ITFLOW_API_KEY"):
        problems = _Problems()
        api_key_value = _read_key_file(Path(key_path), problems)
        api_key_file_problem = problems.items[0] if problems.items else None
    file_checks: dict[str, bool] = {}
    if ca_path := values.get("ITFLOW_CA_FILE"):
        file_checks["ITFLOW_CA_FILE"] = Path(ca_path).is_file()
    if db_path := values.get("MCP_DB_PATH"):
        file_checks["MCP_DB_PATH"] = Path(db_path).resolve().parent.is_dir()
    if cert_path := values.get("MCP_TLS_CERT_FILE"):
        try:
            Path(cert_path).read_bytes()
            file_checks["MCP_TLS_CERT_FILE"] = True
        except OSError:
            file_checks["MCP_TLS_CERT_FILE"] = False
    if key_path := values.get("MCP_TLS_KEY_FILE"):
        try:
            key_file = Path(key_path)
            file_checks["MCP_TLS_KEY_FILE:permissions"] = not (
                os.name == "posix" and key_file.stat().st_mode & 0o077
            )
            file_checks["MCP_TLS_KEY_FILE"] = True
            key_file.read_bytes()
        except OSError:
            file_checks["MCP_TLS_KEY_FILE"] = False
    return validate_settings_mapping(
        values,
        identity_document,
        api_key_value,
        file_checks,
        identity_file_problem=identity_file_problem,
        api_key_file_problem=api_key_file_problem,
    )


def _read_migrated_identity_mapping(database_path: Path) -> Mapping[str, object] | None:
    """Read imported identities for load_settings after the legacy file was renamed."""
    try:
        with sqlite3.connect(f"file:{database_path}?mode=ro", uri=True) as database:
            complete = database.execute(
                "SELECT 1 FROM mcp_settings WHERE key IN "
                "('legacy_import_complete','legacy_import_staged')"
            ).fetchone()
            if complete is None:
                return None
            rows = database.execute(
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,ticket_ids_json "
                "FROM identities WHERE enabled=1 ORDER BY name"
            ).fetchall()
        return {
            "identity": [
                {
                    "name": row[0],
                    "role": row[1],
                    "token_sha256": row[2],
                    "client_ids": json.loads(row[3]),
                    **({} if row[4] is None else {"project_ids": json.loads(row[4])}),
                    **({} if row[5] is None else {"ticket_ids": json.loads(row[5])}),
                }
                for row in rows
            ]
        }
    except (OSError, sqlite3.Error, json.JSONDecodeError, TypeError):
        return None


def _validate_settings(
    raw_values: Mapping[str, str],
    identity_document: Mapping[str, object] | None,
    key_file_value: str | None,
    file_checks: Mapping[str, bool],
    identity_file_problem: str | None,
    api_key_file_problem: str | None,
) -> Settings:
    """Load and validate the settings.

    Args:
        env: Variables to read; defaults to ``os.environ``. Unknown ``ITFLOW_*`` and
            ``MCP_*`` variables are errors (typos must not go unnoticed). Empty values
            count as unset.

    Returns:
        Immutable ``Settings``, including the identities and their token credentials.

    Raises:
        ConfigError: with every problem found. Values are never echoed.
    """
    problems = _Problems()
    values = {k: v for k, v in raw_values.items() if v is not None and v.strip() != ""}

    for name in sorted(values):
        if name.startswith(("ITFLOW_", "MCP_")) and name not in KNOWN_VARIABLES:
            problems.add(f"{name}: unknown variable.")

    def get(name: str) -> str | None:
        raw = values.get(name)
        return None if raw is None else raw.strip()

    def parse[T](name: str, convert: Callable[[str], T | None], rule: str, default: T) -> T:
        raw = get(name)
        if raw is None:
            return default
        result = convert(raw)
        if result is None:
            problems.add(f"{name}: {rule}.")
            return default
        return result

    def required(name: str) -> str | None:
        raw = get(name)
        if raw is None:
            problems.add(f"{name}: required.")
        return raw

    # --- ITFlow connection -------------------------------------------------------
    base_url = ""
    raw_url = required("ITFLOW_BASE_URL")
    host_header = get("ITFLOW_HOST_HEADER") or ""
    if raw_url is not None:
        parts = urlsplit(raw_url)
        try:
            host = parts.hostname
            _ = parts.port
        except ValueError:
            host = None
        if parts.scheme not in {"https", "http"} or not host:
            problems.add("ITFLOW_BASE_URL: must be an http(s) URL with a host.")
        elif parts.username or parts.password or parts.query or parts.fragment:
            problems.add("ITFLOW_BASE_URL: must not contain credentials, query or fragment.")
        elif parts.scheme == "http" and not _is_loopback(host):
            problems.add("ITFLOW_BASE_URL: http is only allowed for loopback hosts; use https.")
        else:
            if host.lower() == "localhost":
                url_port = f":{parts.port}" if parts.port is not None else ""
                base_url = urlunsplit(
                    (parts.scheme, f"127.0.0.1{url_port}", parts.path.rstrip("/"), "", "")
                )
            else:
                base_url = raw_url.rstrip("/")
    if host_header and not re.fullmatch(
        r"(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
        r"(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*",
        host_header,
    ):
        problems.add("ITFLOW_HOST_HEADER: must be a hostname without a port or path.")
    if base_url and _is_loopback(urlsplit(base_url).hostname or "") and not host_header:
        problems.add("ITFLOW_HOST_HEADER: required when ITFLOW_BASE_URL is loopback.")

    key_value: str | None = None
    if get("ITFLOW_API_KEY") and get("ITFLOW_API_KEY_FILE"):
        problems.add("ITFLOW_API_KEY and ITFLOW_API_KEY_FILE: define only one of them.")
    elif get("ITFLOW_API_KEY_FILE"):
        key_value = key_file_value
        if api_key_file_problem is not None:
            problems.add(api_key_file_problem)
    elif get("ITFLOW_API_KEY"):
        key_value = get("ITFLOW_API_KEY")
    else:
        problems.add("ITFLOW_API_KEY_FILE or ITFLOW_API_KEY: one of them is required.")
    if key_value is not None and not _KEY_RE.match(key_value):
        problems.add("The ITFlow API key is empty or contains whitespace or non-ASCII characters.")
        key_value = None

    decrypt_value: str | None = None
    if get("ITFLOW_DECRYPT_PASSWORD") and get("ITFLOW_DECRYPT_PASSWORD_FILE"):
        problems.add(
            "ITFLOW_DECRYPT_PASSWORD and ITFLOW_DECRYPT_PASSWORD_FILE: define only one of them."
        )
    elif get("ITFLOW_DECRYPT_PASSWORD_FILE"):
        decrypt_value = _read_key_file(
            Path(values["ITFLOW_DECRYPT_PASSWORD_FILE"].strip()),
            problems,
            "ITFLOW_DECRYPT_PASSWORD_FILE",
        )
    elif get("ITFLOW_DECRYPT_PASSWORD"):
        decrypt_value = get("ITFLOW_DECRYPT_PASSWORD")
    if decrypt_value is not None and not _KEY_RE.match(decrypt_value):
        problems.add("The ITFlow decrypt password is empty or contains invalid characters.")
        decrypt_value = None

    ca_file: Path | None = None
    if (raw_ca := get("ITFLOW_CA_FILE")) is not None:
        ca_file = Path(raw_ca)
        if not file_checks.get("ITFLOW_CA_FILE", False):
            problems.add("ITFLOW_CA_FILE: the file does not exist.")

    def _timeout(raw: str) -> float | None:
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if 0 < value <= 300 else None

    timeout = parse(
        "ITFLOW_TIMEOUT_SECONDS", _timeout, "must be a number above 0 and at most 300",
        DEFAULT_TIMEOUT_SECONDS,
    )  # fmt: skip

    def _positive_int(raw: str) -> int | None:
        return int(raw) if raw.isascii() and raw.isdecimal() and int(raw) >= 1 else None

    approver = parse("ITFLOW_APPROVER_USER_ID", _positive_int, "must be an integer >= 1", None)

    status_map: dict[str, int] = {}
    if (raw_map := get("ITFLOW_STATUS_MAP")) is not None:
        for item in _csv(raw_map):
            key, sep, raw_id = item.partition("=")
            key, raw_id = key.strip(), raw_id.strip()
            status_id = _positive_int(raw_id) if sep else None
            if not _STATUS_KEY_RE.match(key) or status_id is None:
                problems.add("ITFLOW_STATUS_MAP: entries must look like name=ID with ID >= 1.")
            elif key not in KNOWN_STATUS_KEYS:
                problems.add("ITFLOW_STATUS_MAP: unknown status name.")
            elif status_id in FORBIDDEN_STATUS_IDS:
                problems.add("ITFLOW_STATUS_MAP: status IDs 4 and 5 are not allowed.")
            elif key in status_map:
                problems.add("ITFLOW_STATUS_MAP: duplicate status name.")
            else:
                status_map[key] = status_id

    # --- MCP server ---------------------------------------------------------------
    transport: Literal["stdio", "http"] = "stdio"
    if (raw_transport := get("MCP_TRANSPORT")) is not None:
        if raw_transport.lower() in {"stdio", "http"}:
            transport = "http" if raw_transport.lower() == "http" else "stdio"
        else:
            problems.add("MCP_TRANSPORT: must be 'stdio' or 'http'.")

    # 1.12. The value is not carried in ``Settings``: logging is configured before
    # settings load, because the moment settings fail is when the log matters most. It is
    # validated here anyway, so a typo is reported instead of silently falling back.
    raw_log_format = get("MCP_LOG_FORMAT")
    if raw_log_format is not None and raw_log_format.strip().lower() not in LOG_FORMATS:
        problems.add("MCP_LOG_FORMAT: must be 'text' or 'json'.")

    read_only = parse("MCP_READ_ONLY", _parse_bool, "must be true or false", True)
    gui_enabled = parse("MCP_GUI_ENABLED", _parse_bool, "must be true or false", False)

    client_ids: frozenset[int] = frozenset()
    if (raw_clients := required("MCP_ALLOWED_CLIENT_IDS")) is not None:
        parsed = _id_list(raw_clients, minimum=0)
        if parsed is None:
            problems.add("MCP_ALLOWED_CLIENT_IDS: must be a comma-separated list of integers >= 0.")
        else:
            client_ids = frozenset(parsed)

    project_ids: frozenset[int] | None = None
    if (raw_projects := get("MCP_ALLOWED_PROJECT_IDS")) is not None:
        parsed_projects = _id_list(raw_projects, minimum=1)
        if parsed_projects is None:
            problems.add(
                "MCP_ALLOWED_PROJECT_IDS: must be a comma-separated list of integers >= 1."
            )
        else:
            project_ids = frozenset(parsed_projects)

    db_raw = required("MCP_DB_PATH")
    db_path = Path(db_raw) if db_raw is not None else Path()
    if db_raw is not None and not file_checks.get("MCP_DB_PATH", False):
        problems.add("MCP_DB_PATH: the parent directory does not exist.")

    bind = get("MCP_BIND") or DEFAULT_BIND
    if bind.startswith("[") and bind.endswith("]"):
        inner = bind[1:-1]
        try:
            is_v6 = isinstance(ipaddress.ip_address(inner), ipaddress.IPv6Address)
        except ValueError:
            is_v6 = False
        bind = inner if is_v6 else f"[{inner}]"  # a bracketed non-IPv6 stays invalid
    exposed = False
    if bind.startswith("[") or bind.endswith("]"):
        problems.add(
            "MCP_BIND: must be a loopback address (127.0.0.1, ::1 or localhost) or one "
            "specific private address (10/8, 172.16/12, 192.168/16 or fc00::/7)."
        )
        bind = DEFAULT_BIND
    elif _is_loopback(bind):
        if bind.lower() == "localhost":
            bind = "127.0.0.1"
    elif _is_private_bind(bind):
        exposed = True
    else:
        problems.add(
            "MCP_BIND: must be a loopback address (127.0.0.1, ::1 or localhost) or one "
            "specific private address (10/8, 172.16/12, 192.168/16 or fc00::/7)."
        )
        bind = DEFAULT_BIND

    tls_cert: Path | None = None
    tls_key: Path | None = None
    raw_cert, raw_key = get("MCP_TLS_CERT_FILE"), get("MCP_TLS_KEY_FILE")
    if (raw_cert is None) != (raw_key is None):
        problems.add("MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE: define both or neither.")
    elif raw_cert is not None and raw_key is not None:
        tls_cert, tls_key = Path(raw_cert), Path(raw_key)
        if not file_checks.get("MCP_TLS_CERT_FILE", False):
            problems.add("MCP_TLS_CERT_FILE: the file does not exist or cannot be read.")
        if not file_checks.get("MCP_TLS_KEY_FILE:permissions", True):
            problems.add("MCP_TLS_KEY_FILE: permissions must be 0600 or stricter.")
        if not file_checks.get("MCP_TLS_KEY_FILE", False):
            problems.add("MCP_TLS_KEY_FILE: the file does not exist or cannot be read.")
    if exposed and tls_cert is None:
        problems.add(
            "MCP_BIND: a non-loopback address requires MCP_TLS_CERT_FILE and MCP_TLS_KEY_FILE."
        )

    def _port(raw: str) -> int | None:
        return int(raw) if raw.isascii() and raw.isdecimal() and 1 <= int(raw) <= 65535 else None

    port = parse("MCP_PORT", _port, "must be an integer from 1 to 65535", DEFAULT_PORT)

    hosts = tuple(_csv(get("MCP_ALLOWED_HOSTS") or "")) or DEFAULT_ALLOWED_HOSTS
    if any(not _HOST_RE.match(h) for h in hosts):
        problems.add("MCP_ALLOWED_HOSTS: entries must be host or host:port patterns.")
    if exposed:
        if get("MCP_ALLOWED_HOSTS") is None:
            problems.add("MCP_ALLOWED_HOSTS: required when MCP_BIND is not loopback.")
        elif any("*" in _host_part(h) for h in hosts):
            problems.add("MCP_ALLOWED_HOSTS: the host part must not contain a wildcard.")
        if "mcp-flow.miautrix.tech" not in hosts:
            problems.add("MCP_ALLOWED_HOSTS: must include mcp-flow.miautrix.tech.")
        if "mcp-flow.miautrix.tech" in hosts:
            hosts = (*hosts, "mcp-flow.miautrix.tech:8765")
        elif "mcp-flow.miautrix.tech:8765" in hosts:
            hosts = (*hosts, "mcp-flow.miautrix.tech")
    sources: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    if (raw_sources := get("MCP_ALLOWED_SOURCES")) is not None:
        for item in _csv(raw_sources):
            network = _parse_source(item)
            if network is None:
                problems.add(
                    "MCP_ALLOWED_SOURCES: entries must be private or loopback IP addresses "
                    "or strict CIDR networks, not wider than /16 (IPv4) or /48 (IPv6)."
                )
                break
            sources.append(network)
    if exposed and not _csv(get("MCP_ALLOWED_SOURCES") or ""):
        problems.add("MCP_ALLOWED_SOURCES: required when MCP_BIND is not loopback.")
    origins = tuple(_csv(get("MCP_ALLOWED_ORIGINS") or ""))
    if any(not _ORIGIN_RE.match(o) for o in origins):
        problems.add("MCP_ALLOWED_ORIGINS: entries must look like https://host[:port].")

    # --- Identities ---------------------------------------------------------------
    identities_raw = required("MCP_IDENTITIES_FILE")
    identities_file = Path(identities_raw) if identities_raw is not None else Path()
    if identity_file_problem is not None:
        problems.add(identity_file_problem)
    identities: tuple[Identity, ...] = ()
    credentials: tuple[TokenCredential, ...] = ()
    if identity_document is not None:
        identities, credentials, identity_problems = validate_identity_mapping(identity_document)
        problems.items.extend(identity_problems)

    stdio_identity = get("MCP_STDIO_IDENTITY")
    if transport == "stdio":
        if stdio_identity is None:
            problems.add("MCP_STDIO_IDENTITY: required when MCP_TRANSPORT is stdio.")
        elif identities and stdio_identity not in {i.name for i in identities}:
            problems.add("MCP_STDIO_IDENTITY: does not name an identity of the identities file.")

    if problems.items:
        raise ConfigError(problems.items)

    return Settings(
        itflow_base_url=base_url,
        itflow_host_header=host_header,
        itflow_api_key=Secret(key_value or ""),
        itflow_decrypt_password=Secret(decrypt_value) if decrypt_value else None,
        itflow_ca_file=ca_file,
        itflow_timeout_seconds=timeout,
        itflow_approver_user_id=approver,
        itflow_status_map=MappingProxyType(dict(status_map)),
        identities_file=identities_file,
        stdio_identity=stdio_identity,
        allowed_client_ids=client_ids,
        allowed_project_ids=project_ids,
        read_only=read_only,
        db_path=db_path,
        transport=transport,
        bind=bind,
        port=port,
        allowed_hosts=hosts,
        allowed_origins=origins,
        identities=identities,
        credentials=credentials,
        tls_cert_file=tls_cert,
        tls_key_file=tls_key,
        allowed_sources=tuple(sources),
        gui_enabled=gui_enabled,
    )
