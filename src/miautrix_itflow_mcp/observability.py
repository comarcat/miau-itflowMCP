"""Structured logging: one JSON line per event, with a field allowlist (1.12).

Why this module exists at all. Until 1.12 the server logged with ``logging`` and
deliberately poor messages: an operator reading ``journalctl`` saw that something was
refused but not what, because every richer message risked carrying ITFlow text or a token
into a file nobody treats as sensitive. That trade bought safety and paid for it with
blindness. The way out is not richer prose, it is **structure with a closed vocabulary**:
a log line carries named fields, and a field that is not on the list does not get written,
however it was passed in.

Three decisions worth stating, because they are what makes this safe rather than merely
tidy:

1. **The allowlist drops, it does not stringify.** ``LOG_FIELDS`` is the whole vocabulary.
   A caller that writes ``extra={"fields": {"payload": body}}`` gets a line without
   ``payload``; it does not get a truncated or hashed body. Dropping is the only behaviour
   that cannot be defeated by a value shaped unlike what the author expected.

2. **The facts come from the audit row, not from a second bookkeeping path.** The runner
   assembles one dict per call and writes it to the ``audit`` table; the same dict becomes
   the log line. A metric or a log that is collected separately from the audit can
   disagree with it, and then an operator has two numbers and no truth. Here they cannot
   disagree: there is one source. That dict is already secret-free by construction --
   it holds ``payload_hash`` and never the payload, ``error_code`` and never the message.

3. **The format is chosen from the environment at process start, not from settings.**
   Settings live in SQLite since 1.5 and can fail to load; the moment settings fail is
   exactly the moment an operator needs the log. So ``MCP_LOG_FORMAT`` is read before
   anything else and is the one knob that works with the database unavailable.

What this module does **not** do: it does not ship logs anywhere, it does not sample, and
it does not add a request id beyond the ``audit_key`` and ``correlation_id`` the audit row
already carries. Correlating a whole agent session is a different feature and needs an
owner decision (see the note on ``correlation_id`` in ``runner.py``).
"""

from __future__ import annotations

import json
import logging
import os
import platform
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, TextIO

if TYPE_CHECKING:
    from .config import Settings

LOG_FIELDS: Final[frozenset[str]] = frozenset(
    {
        # Who and what, as the audit row names them.
        "identity",
        "agent_id",
        "tool",
        "outcome",
        "error_code",
        "duration_ms",
        # The ITFlow coordinates of the call. Identifiers only: never a subject, a name or
        # any other ITFlow text (D-41).
        "client_id",
        "project_id",
        "ticket_id",
        "entity_id",
        # Idempotency and correlation, already in the audit row.
        "operation_id",
        "correlation_id",
        "payload_hash",
        "audit_key",
        # Process-level facts an operator needs to read a log at all.
        "event",
        "component",
        "version",
        "transport",
        "pid",
        "count",
        "status_code",
        "reason",
    }
)
"""Every field a structured line may carry. Anything else is dropped, not rewritten.

Deliberately absent, and the reason: ``payload`` and ``result`` (they are ITFlow or agent
content), ``token``, ``api_key`` and ``password`` (secrets never reach a log, by D-41 and
the ERR-048 rule), ``error_message`` (an upstream message can quote a ticket back) and
``intent`` (an agent writes it for the panel, not for a log collector).
"""

LOG_FORMATS: Final[frozenset[str]] = frozenset({"text", "json"})
"""The accepted values of ``MCP_LOG_FORMAT``. ``text`` is the default and the 1.11 behaviour."""

CALL_LOGGER: Final[str] = "miautrix_itflow_mcp.calls"
"""The logger the per-call line goes to, kept separate so its level is its own.

In ``text`` mode there is no formatter to render fields, so a per-call line would read
``INFO:...:tool.call`` and say nothing while still filling ``journalctl`` -- noise without
information, and a volume change nobody asked for on a server that upgrades. So this
logger is raised to ``INFO`` only in ``json`` mode; in ``text`` mode the server logs
exactly what 1.11 logged.

A level and not a flag, because a level is what ``logging`` already understands: an
``ERROR`` on this logger still gets through in either mode, which is what makes
``audit.persist_failed`` reliable. That line is the only record left when the audit table
is the thing that failed, so it must not depend on a format choice.
"""

_SCALARS: Final[tuple[type, ...]] = (str, int, float, bool)

HANDLER_NAME: Final[str] = "miautrix-itflow-mcp"
"""Marks the handler this module installs, so it replaces its own and nothing else."""


def allowed_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The subset of ``fields`` a log line may carry, with everything else dropped.

    A value survives only if its key is in :data:`LOG_FIELDS` **and** it is a scalar or
    ``None``. The second half matters as much as the first: a dict or a list under an
    allowed key would serialise whatever it contains, which is the leak the allowlist
    exists to prevent. ``None`` is kept rather than dropped because "this call had no
    project" and "nobody recorded a project" are different facts, and the audit table
    already distinguishes them.
    """
    kept: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in LOG_FIELDS:
            continue
        if value is None or isinstance(value, _SCALARS):
            kept[key] = value
    return kept


class JsonFormatter(logging.Formatter):
    """One JSON object per line: timestamp, level, logger, message, allowed fields.

    The message is still the formatted ``logging`` message, because existing call sites
    pass their facts positionally and rewriting all of them would be a bigger change than
    1.12 asks for. New call sites should put facts in ``extra={"fields": {...}}``, where
    they survive as real JSON values an operator can filter on.

    An exception is reported as its type only. A traceback can quote a line of data that
    came from ITFlow, and the audit row plus the error code already say what failed.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        raw = getattr(record, "fields", None)
        if isinstance(raw, Mapping):
            payload.update(allowed_fields(raw))
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str)


def resolve_log_format(raw: str | None) -> str:
    """The log format to use, from the raw environment value.

    An unrecognised value falls back to ``text`` instead of refusing to start. Logging is
    the thing that tells an operator why the server would not start; making a typo here
    fatal would take that away at the worst moment. The typo is still caught -- the
    configuration validator rejects an unknown value of a known variable -- but by the
    validator, which can say so in a log line, rather than by the logger itself.
    """
    if raw is None:
        return "text"
    candidate = raw.strip().lower()
    return candidate if candidate in LOG_FORMATS else "text"


def configure_logging(
    *, stream: TextIO, log_format: str, level: int = logging.INFO
) -> logging.Handler:
    """Install this server's handler on the root logger and return it.

    Calling it twice in one process -- which the test suite does -- leaves one handler and
    not two copies of every line, because a handler installed by an earlier call is
    removed first. **Only our own**: a handler somebody else attached to the root logger
    stays. Evicting every handler looks tidier and is wrong, because the root logger is
    shared -- ``pytest``'s ``caplog`` attaches one there, and tearing it out made three
    unrelated tests stop seeing the lines they assert on. A library replacing handlers it
    did not install is a library that breaks its host.
    """
    handler = logging.StreamHandler(stream)
    handler.set_name(HANDLER_NAME)
    if log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    root = logging.getLogger()
    for existing in list(root.handlers):
        if existing.get_name() == HANDLER_NAME:
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger(CALL_LOGGER).setLevel(logging.INFO if log_format == "json" else logging.ERROR)
    return handler


SCHEMA_FACTS: Final[tuple[str, ...]] = (
    "user_version",
    "tables",
    "audit_rows",
    "admin_audit_rows",
    "operations_rows",
    "oldest_audit_at",
    "newest_audit_at",
)
"""The database facts a bundle reports. Counts and names; never a row of either table."""


def diagnostic_bundle(
    settings: Settings | None,
    schema: Mapping[str, Any],
    *,
    log_format: str,
    version: str,
) -> dict[str, Any]:
    """Everything another administrator needs to diagnose this server, and no secret (1.12).

    Built as an **explicit projection**: every field is named here. It is deliberately not
    a walk over ``Settings``, because walking it would mean the next field anybody adds
    appears in the bundle by default, and the next field might be a secret. Naming the
    fields means a new one is absent until somebody decides it belongs.

    A setting that holds a secret is reported as ``..._configured: true|false`` and never
    as a value, a prefix or a length (D-41, and the ERR-048 rule). An identity is reported
    by name, role, scope and how many tools it can actually call -- never by token or hash.

    Nothing here reads ITFlow, so a bundle can be produced when ITFlow is down, which is a
    large share of the cases where one is wanted. ``settings`` may be ``None``: a server
    whose settings would not load is exactly when a bundle is most useful, and the fields
    come back as ``None`` rather than the function refusing.
    """
    from .models import LOCAL_WRITES, MUTATIONS, ToolName, tools_for_identity

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "server": {
            "version": version,
            "python": platform.python_version(),
            "platform": platform.system(),
            "sqlite": sqlite3.sqlite_version,
            "pid": os.getpid(),
        },
        "configuration": {
            "transport": settings.transport if settings else None,
            "bind": settings.bind if settings else None,
            "port": settings.port if settings else None,
            "read_only": settings.read_only if settings else None,
            "gui_enabled": settings.gui_enabled if settings else None,
            "allowed_hosts": list(settings.allowed_hosts) if settings else [],
            "allowed_origins": list(settings.allowed_origins) if settings else [],
            "allowed_sources": [str(net) for net in settings.allowed_sources] if settings else [],
            "allowed_client_ids": sorted(settings.allowed_client_ids) if settings else [],
            "allowed_project_ids": (
                sorted(settings.allowed_project_ids)
                if settings and settings.allowed_project_ids is not None
                else None
            ),
            "itflow_timeout_seconds": settings.itflow_timeout_seconds if settings else None,
            "itflow_status_map": dict(settings.itflow_status_map) if settings else {},
            "tls_configured": bool(settings and settings.tls_cert_file and settings.tls_key_file),
            # Secrets: whether they are set, and nothing else.
            "itflow_api_key_configured": bool(settings and settings.itflow_api_key),
            "itflow_decrypt_password_configured": bool(
                settings and settings.itflow_decrypt_password
            ),
            "log_format": log_format,
        },
        "identities": [
            {
                "name": identity.name,
                "role": identity.role.value,
                # Only live identities reach ``Settings``; a revoked one is absent rather
                # than listed as disabled, exactly as everywhere else.
                "expires_at": identity.expires_at,
                "effective_tools": len(tools_for_identity(identity)),
                "client_ids": sorted(identity.client_ids),
                "project_ids": (
                    sorted(identity.project_ids) if identity.project_ids is not None else None
                ),
                "ticket_ids": (
                    sorted(identity.ticket_ids) if identity.ticket_ids is not None else None
                ),
            }
            for identity in (settings.identities if settings else ())
        ],
        "database": {name: schema.get(name) for name in SCHEMA_FACTS},
        "tools": {
            "total": len(ToolName),
            "mutations": len(MUTATIONS),
            "local_writes": len(LOCAL_WRITES),
        },
    }
