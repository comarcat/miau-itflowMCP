"""Versioned administration storage and authenticated encryption for recoverable secrets."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import os
import secrets
import sqlite3
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..config import (
    DEFAULT_TOKEN_DAYS,
    ConfigError,
    Settings,
    SettingsSnapshot,
    validate_identity_mapping,
    validate_settings_mapping,
)

if TYPE_CHECKING:
    from ..runtime import RuntimeSnapshot
    from .database import Database

_ALGORITHM = "AES-256-GCM"
_VERSION = 1
_PUBLIC_REPLY_DEFAULTS: dict[str, object] = {
    "public_reply_enabled": False,
    "public_reply_company_name": "",
    "public_reply_client_ids": [],
    "public_reply_ticket_cooldown_minutes": 10,
    "public_reply_client_daily_limit": 20,
}
_PUBLIC_REPLY_REASONS = frozenset(
    {
        "global_disabled",
        "identity_not_permitted",
        "scope_not_permitted",
        "client_not_allowed",
        "missing_company_name",
        "ticket_cooldown",
        "client_daily_limit",
        "source_already_claimed",
        "operation_in_progress",
    }
)
_SQLITE_INTEGER_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class PublicReplyClaim:
    """Persistent idempotent claim for one public-reply operation and source reply."""

    disposition: str
    reason_code: str | None = None
    reply_id: int | None = None
    trigger_reply_id: int | None = None
    company_signature: str | None = None


def _utc_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware datetime is required.")
    try:
        return value.astimezone(UTC).isoformat()
    except (OverflowError, ValueError):
        raise ValueError("Datetime is outside the representable UTC range.") from None


def _subtract_utc_minutes(value: datetime, minutes: int) -> tuple[datetime, bool]:
    """Subtract an SQLite-valid minute count, saturating at datetime.min UTC.

    SQLite accepts signed 64-bit integers, but datetime.timedelta does not accept that
    many minutes. Computing the bounded UTC offset in microseconds avoids that overflow.
    """
    normalized = value.astimezone(UTC)
    elapsed = normalized - datetime.min.replace(tzinfo=UTC)
    elapsed_microseconds = (
        elapsed.days * 86_400_000_000 + elapsed.seconds * 1_000_000 + elapsed.microseconds
    )
    delta_microseconds = minutes * 60_000_000
    saturated = delta_microseconds > elapsed_microseconds
    return (
        datetime.min.replace(tzinfo=UTC)
        + timedelta(microseconds=max(0, elapsed_microseconds - delta_microseconds)),
        saturated,
    )


def secret_key_from_environment(value: str | None) -> bytes:
    """Decode the 32-byte base64 key; messages never include the supplied value."""
    if value is None:
        raise ConfigError(["MCP_SECRET_KEY: required."])
    try:
        key = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ConfigError(["MCP_SECRET_KEY: must be base64-encoded 32 bytes."]) from None
    if len(key) != 32:
        raise ConfigError(["MCP_SECRET_KEY: must be base64-encoded 32 bytes."])
    return key


def _derive_key(master: bytes, secret_type: str) -> bytes:
    return HKDF(
        algorithm=SHA256(),
        length=32,
        salt=None,
        info=f"miautrix-itflow-mcp:secret:{secret_type}".encode(),
    ).derive(master)


def encrypt_secret(
    master: bytes, secret_type: str, row_key: str, value: str
) -> tuple[str, int, str, bytes, bytes]:
    """Return the AES-GCM envelope fields with row-bound additional authenticated data."""
    nonce = os.urandom(12)
    key_id = hashlib.sha256(master).hexdigest()[:16]
    aad = f"{secret_type}\0{row_key}".encode()
    ciphertext = AESGCM(_derive_key(master, secret_type)).encrypt(nonce, value.encode("utf-8"), aad)
    return _ALGORITHM, _VERSION, key_id, nonce, ciphertext


def decrypt_secret(
    master: bytes,
    secret_type: str,
    row_key: str,
    envelope: tuple[str, int, str, bytes, bytes],
) -> str:
    """Decrypt one envelope, collapsing all corruption and key failures to a safe message."""
    algorithm, version, key_id, nonce, ciphertext = envelope
    expected_key_id = hashlib.sha256(master).hexdigest()[:16]
    if algorithm != _ALGORITHM or version != _VERSION or key_id != expected_key_id:
        raise ConfigError(["MCP_SECRET_KEY: secret envelope cannot be decrypted."])
    try:
        aad = f"{secret_type}\0{row_key}".encode()
        return (
            AESGCM(_derive_key(master, secret_type)).decrypt(nonce, ciphertext, aad).decode("utf-8")
        )
    except (InvalidTag, ValueError, UnicodeDecodeError):
        raise ConfigError(["MCP_SECRET_KEY: secret envelope cannot be decrypted."]) from None


def legacy_identity_mapping(path: Path) -> Mapping[str, object]:
    """Read the legacy TOML mapping without retaining raw token values in errors."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise ConfigError(["MCP_IDENTITIES_FILE: the file cannot be read or parsed."]) from None


class AdminStorage:
    """Administration records attached to the same Database instance as runner writes."""

    def __init__(self, database: Database, secret_key: bytes) -> None:
        self.database = database
        self.secret_key = secret_key
        self.snapshot: SettingsSnapshot | RuntimeSnapshot | None = None
        self.boot_settings: Settings | None = None
        self.boot_environment: Mapping[str, str] | None = None

    async def create_admin(self, username: str, email: str, encoded_password: str) -> None:
        """Create an administrator and record the installer action atomically."""
        if not username or len(username) > 128 or len(email) > 320:
            raise ValueError("Invalid administrator details.")
        timestamp = datetime.now(UTC).isoformat()

        def insert(db: sqlite3.Connection) -> None:
            try:
                db.execute(
                    "INSERT INTO admin_users(username,email,password_hash) VALUES(?,?,?)",
                    (username, email, encoded_password),
                )
            except sqlite3.IntegrityError:
                raise ValueError("Administrator already exists.") from None
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    "installer",
                    "admin.created",
                    "installer",
                    json.dumps({"username": username}, separators=(",", ":")),
                ),
            )

        await self.database.admin_write(insert)

    async def import_legacy(
        self,
        settings: Settings,
        identities_path: Path,
        api_key_path: Path | None,
    ) -> None:
        """Import and verify legacy inputs, then rename them without deleting either source."""
        marker = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_complete'"
            ).fetchone()
        )
        if marker is not None:
            return
        await asyncio.to_thread(self._check_rename_targets, identities_path, api_key_path)
        staged = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_staged'"
            ).fetchone()
        )
        if staged is not None:
            await asyncio.to_thread(self._finish_renames, identities_path, api_key_path)
            await self.database.admin_write(
                lambda db: db.execute(
                    "INSERT INTO mcp_settings(key,value_json) "
                    "VALUES('legacy_import_complete','true')"
                )
            )
            return
        identity_data = await asyncio.to_thread(legacy_identity_mapping, identities_path)
        identities, credentials, problems = validate_identity_mapping(identity_data)
        if problems:
            raise ConfigError(list(problems))
        api_key = settings.itflow_api_key.reveal()
        if api_key_path is not None:
            try:
                file_api_key = await asyncio.to_thread(
                    lambda: api_key_path.read_text(encoding="utf-8").strip()
                )
            except (OSError, UnicodeDecodeError):
                raise ConfigError(["ITFLOW_API_KEY_FILE: the file cannot be read."]) from None
            if not secrets.compare_digest(file_api_key, api_key):
                raise ConfigError(["ITFLOW_API_KEY_FILE: it differs from validated configuration."])
            api_key = file_api_key
        api_key_envelope = encrypt_secret(self.secret_key, "itflow_api_key", "primary", api_key)
        settings_rows = {
            "read_only": settings.read_only,
            "allowed_client_ids": sorted(settings.allowed_client_ids),
            "allowed_project_ids": (
                None
                if settings.allowed_project_ids is None
                else sorted(settings.allowed_project_ids)
            ),
            "allowed_sources": [
                str(item)
                for item in (settings.allowed_sources or (ipaddress.ip_network("127.0.0.0/8"),))
            ],
            "itflow_base_url": settings.itflow_base_url,
            "itflow_host_header": settings.itflow_host_header,
        }

        def insert(db: sqlite3.Connection) -> None:
            for identity, credential in zip(identities, credentials, strict=True):
                db.execute(
                    # ERR-066: the agent_id must be minted here. Migration 006 gave the
                    # column a DEFAULT '' and a UNIQUE index, so an import that left it
                    # out wrote '' for every row and the **second** identity collided.
                    # Production never saw it -- its import happened before 006 and the
                    # migration backfilled those rows -- but a fresh install, and above
                    # all a rebuild from scratch after a disaster, could not import more
                    # than one identity.
                    "INSERT INTO identities(name,role,token_sha256,client_ids_json,"
                    "project_ids_json,ticket_ids_json,agent_id) VALUES(?,?,?,?,?,?,?)",
                    (
                        identity.name,
                        identity.role.value,
                        credential.token_sha256,
                        json.dumps(sorted(identity.client_ids)),
                        None
                        if identity.project_ids is None
                        else json.dumps(sorted(identity.project_ids)),
                        None
                        if identity.ticket_ids is None
                        else json.dumps(sorted(identity.ticket_ids)),
                        identity.agent_id or secrets.token_bytes(16).hex(),
                    ),
                )
            for key, value in settings_rows.items():
                db.execute(
                    "INSERT INTO mcp_settings(key,value_json) VALUES(?,?)",
                    (key, json.dumps(value, separators=(",", ":"))),
                )
            db.execute(
                "INSERT INTO mcp_secrets(key,identity_name,algorithm,version,key_id,nonce,"
                "ciphertext) VALUES('itflow_api_key',NULL,?,?,?,?,?)",
                api_key_envelope,
            )
            stored = db.execute(
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,ticket_ids_json "
                "FROM identities ORDER BY name"
            ).fetchall()
            expected = sorted(
                (
                    identity.name,
                    identity.role.value,
                    credential.token_sha256,
                    json.dumps(sorted(identity.client_ids)),
                    None
                    if identity.project_ids is None
                    else json.dumps(sorted(identity.project_ids)),
                    None
                    if identity.ticket_ids is None
                    else json.dumps(sorted(identity.ticket_ids)),
                )
                for identity, credential in zip(identities, credentials, strict=True)
            )
            if sorted(tuple(row) for row in stored) != expected:
                raise ConfigError(["MCP_IDENTITIES_FILE: imported identity verification failed."])
            envelope_row = db.execute(
                "SELECT algorithm,version,key_id,nonce,ciphertext FROM mcp_secrets "
                "WHERE key='itflow_api_key' AND identity_name IS NULL"
            ).fetchone()
            if envelope_row is None or not secrets.compare_digest(
                decrypt_secret(self.secret_key, "itflow_api_key", "primary", tuple(envelope_row)),
                api_key,
            ):
                raise ConfigError(["ITFLOW_API_KEY_FILE: imported key verification failed."])
            db.execute(
                "INSERT INTO mcp_settings(key,value_json) VALUES('legacy_import_staged','true')"
            )

        await self.database.admin_write(insert)
        await asyncio.to_thread(self._finish_renames, identities_path, api_key_path)
        await self.database.admin_write(
            lambda db: db.execute(
                "INSERT INTO mcp_settings(key,value_json) VALUES('legacy_import_complete','true')"
            )
        )

    async def resume_import(self, identities_path: Path, api_key_path: Path | None) -> None:
        """Finish filesystem steps after a committed staged import, without re-reading sources."""
        marker = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_complete'"
            ).fetchone()
        )
        if marker is not None:
            return
        staged = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_staged'"
            ).fetchone()
        )
        if staged is None:
            raise ConfigError(["MCP_IDENTITIES_FILE: one-way import has not been staged."])
        await asyncio.to_thread(self._finish_renames, identities_path, api_key_path)
        await self.database.admin_write(
            lambda db: db.execute(
                "INSERT INTO mcp_settings(key,value_json) VALUES('legacy_import_complete','true')"
            )
        )

    @staticmethod
    def _check_rename_targets(identities_path: Path, api_key_path: Path | None) -> None:
        for path in (identities_path, api_key_path):
            if path is None:
                continue
            if path.exists() and Path(str(path) + ".migrated").exists():
                raise ConfigError([f"Migration target already exists: {path.name}.migrated."])

    @staticmethod
    def _finish_renames(identities_path: Path, api_key_path: Path | None) -> None:
        AdminStorage._check_rename_targets(identities_path, api_key_path)
        for path in (identities_path, api_key_path):
            if path is None:
                continue
            if path.exists():
                target = Path(str(path) + ".migrated")
                if os.name == "posix":
                    with path.open("rb") as source:
                        os.fsync(source.fileno())
                os.replace(path, target)
                if os.name == "posix":
                    descriptor = os.open(target.parent, os.O_RDONLY)
                    try:
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)

    async def load_identity_mapping(self) -> Mapping[str, object]:
        """Return parsed rows in the same mapping shape used by TOML validation."""
        rows = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,"
                "ticket_ids_json,agent_id,expires_at,allowed_tools_json,denied_tools_json,"
                "allowed_credential_scopes_json "
                "FROM identities WHERE enabled=1 ORDER BY name"
            ).fetchall()
        )
        return {
            "identity": [
                {
                    "name": row[0],
                    "role": row[1],
                    "token_sha256": row[2],
                    "client_ids": json.loads(row[3]),
                    **({} if row[4] is None else {"project_ids": json.loads(row[4])}),
                    **({} if row[5] is None else {"ticket_ids": json.loads(row[5])}),
                    **({} if not row[6] else {"agent_id": row[6]}),
                    **({} if not row[7] else {"expires_at": row[7]}),
                    **({} if not row[8] else {"allowed_tools": json.loads(row[8])}),
                    **({} if not row[9] else {"denied_tools": json.loads(row[9])}),
                    **({} if not row[10] else {"allowed_credential_scopes": json.loads(row[10])}),
                }
                for row in rows
            ]
        }

    async def load_settings_mapping(self) -> dict[str, object]:
        """Read user-editable values only; boot-owned ceilings never enter this mapping."""
        rows = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT key,value_json FROM mcp_settings WHERE key NOT IN "
                "('legacy_import_complete','legacy_import_staged')"
            ).fetchall()
        )
        return {str(key): json.loads(value) for key, value in rows}

    async def load_public_reply_configuration(self) -> dict[str, object]:
        """Return public reply controls and redacted aggregate decisions for the panel."""
        settings = await self.load_settings_mapping()
        values = dict(_PUBLIC_REPLY_DEFAULTS)
        values.update({key: settings[key] for key in _PUBLIC_REPLY_DEFAULTS if key in settings})
        metrics_end = datetime.now(UTC)
        metrics_start = metrics_end - timedelta(days=30)

        def read(db: sqlite3.Connection) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
            identities = db.execute(
                "SELECT i.name,i.enabled,COALESCE(p.enabled,0) "
                "FROM identities AS i LEFT JOIN public_reply_identity_permissions AS p "
                "ON p.identity_name=i.name ORDER BY i.name"
            ).fetchall()
            decisions = db.execute(
                "SELECT decision,reason_code,count(*) FROM public_reply_rate_events "
                "WHERE occurred_at_utc>=? AND occurred_at_utc<=? "
                "GROUP BY decision,reason_code "
                "ORDER BY decision,reason_code",
                (_utc_text(metrics_start), _utc_text(metrics_end)),
            ).fetchall()
            return identities, decisions

        identities, decisions = await self.database.admin_read(read)
        return {
            **values,
            "identity_permissions": [
                {"name": str(row[0]), "identity_enabled": bool(row[1]), "enabled": bool(row[2])}
                for row in identities
            ],
            "rate_decisions_30d": [
                {"decision": str(row[0]), "reason": row[1], "count": int(row[2])}
                for row in decisions
            ],
        }

    async def public_reply_identity_permission(self, identity_name: str) -> bool:
        """Return true only for an existing, active identity with an explicit grant."""
        row = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT i.enabled,COALESCE(p.enabled,0) FROM identities AS i "
                "LEFT JOIN public_reply_identity_permissions AS p ON p.identity_name=i.name "
                "WHERE i.name=?",
                (identity_name,),
            ).fetchone()
        )
        return row is not None and bool(row[0]) and bool(row[1])

    async def credential_metadata_requests(self) -> list[dict[str, object]]:
        rows = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT id,identity_name,credential_id,status,created_at FROM "
                "credential_metadata_requests ORDER BY created_at DESC,id DESC LIMIT 500"
            ).fetchall()
        )
        return [
            {
                "request_id": int(row[0]),
                "identity": str(row[1]),
                "credential_id": int(row[2]),
                "status": str(row[3]),
                "created_at": str(row[4]),
            }
            for row in rows
        ]

    async def decide_credential_metadata_request(
        self,
        request_id: int,
        *,
        approve: bool,
        actor: str,
        source: str,
    ) -> bool:
        """Deny locally; refuse grants until credential ownership is trusted and rechecked."""
        if approve:
            return False
        now = _utc_text(datetime.now(UTC))

        def write(db: sqlite3.Connection) -> bool:
            row = db.execute(
                "SELECT identity_name,credential_id,status "
                "FROM credential_metadata_requests WHERE id=?",
                (request_id,),
            ).fetchone()
            if row is None or row[2] != "pending":
                return False
            db.execute(
                "UPDATE credential_metadata_requests SET status='denied',decided_at=? WHERE id=?",
                (now, request_id),
            )
            db.execute(
                "INSERT INTO admin_audit("
                "timestamp,actor,action,source,detail_json) VALUES(?,?,?,?,?)",
                (
                    now,
                    actor,
                    "credential_metadata.denied",
                    source,
                    json.dumps(
                        {"request_id": request_id, "credential_id": int(row[1])},
                        separators=(",", ":"),
                    ),
                ),
            )
            return True

        return await self.database.admin_write(write)

    async def refuse_credential_metadata_grant(
        self, request_id: int, *, actor: str, source: str
    ) -> bool:
        """Audit a grant refusal without changing the pending request or creating a grant."""
        now = _utc_text(datetime.now(UTC))

        def write(db: sqlite3.Connection) -> bool:
            row = db.execute(
                "SELECT credential_id,status FROM credential_metadata_requests WHERE id=?",
                (request_id,),
            ).fetchone()
            if row is None or row[1] != "pending":
                return False
            db.execute(
                "INSERT INTO admin_audit("
                "timestamp,actor,action,source,detail_json) VALUES(?,?,?,?,?)",
                (
                    now,
                    actor,
                    "credential_metadata.grant_refused",
                    source,
                    json.dumps(
                        {"request_id": request_id, "credential_id": int(row[0])},
                        separators=(",", ":"),
                    ),
                ),
            )
            return True

        return await self.database.admin_write(write)

    async def save_public_reply_configuration(
        self,
        proposal: Mapping[str, object],
        actor: str,
        source: str,
    ) -> None:
        """Validate and atomically save controls, grants, and a redacted admin audit row."""
        expected = {
            "enabled",
            "company_name",
            "client_ids",
            "ticket_cooldown_minutes",
            "client_daily_limit",
            "identity_permissions",
        }
        if set(proposal) != expected:
            raise ConfigError(["Public reply settings are invalid."])
        enabled = proposal["enabled"]
        company_name = proposal["company_name"]
        client_ids = proposal["client_ids"]
        cooldown = proposal["ticket_cooldown_minutes"]
        daily_limit = proposal["client_daily_limit"]
        permissions = proposal["identity_permissions"]
        if not isinstance(enabled, bool):
            raise ConfigError(["Public reply settings are invalid."])
        if not isinstance(company_name, str):
            raise ConfigError(["Public reply settings are invalid."])
        if any(ord(character) < 32 or 127 <= ord(character) < 160 for character in company_name):
            raise ConfigError(["Company name must not contain control characters."])
        company_name = company_name.strip()
        if enabled and not company_name:
            raise ConfigError(["A company name is required to enable public replies."])
        if (
            not isinstance(client_ids, list)
            or any(
                not isinstance(item, int)
                or isinstance(item, bool)
                or item < 0
                or item > _SQLITE_INTEGER_MAX
                for item in client_ids
            )
            or len(set(client_ids)) != len(client_ids)
        ):
            raise ConfigError(["Public reply client IDs are invalid."])
        for value in (cooldown, daily_limit):
            if (
                not isinstance(value, int)
                or isinstance(value, bool)
                or value <= 0
                or value > _SQLITE_INTEGER_MAX
            ):
                raise ConfigError(["Public reply limits must be positive integers."])
        if not isinstance(permissions, dict) or any(
            not isinstance(name, str) or not name or not isinstance(grant, bool)
            for name, grant in permissions.items()
        ):
            raise ConfigError(["Identity permissions are invalid."])

        encoded = {
            "public_reply_enabled": enabled,
            "public_reply_company_name": company_name,
            "public_reply_client_ids": client_ids,
            "public_reply_ticket_cooldown_minutes": cooldown,
            "public_reply_client_daily_limit": daily_limit,
        }
        timestamp = datetime.now(UTC).isoformat()

        def write(db: sqlite3.Connection) -> None:
            for name in permissions:
                if db.execute("SELECT 1 FROM identities WHERE name=?", (name,)).fetchone() is None:
                    raise ConfigError(["Identity permissions refer to an unavailable identity."])
            for key, value in encoded.items():
                db.execute(
                    "INSERT INTO mcp_settings(key,value_json) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                    (key, json.dumps(value, separators=(",", ":"))),
                )
            db.execute("DELETE FROM public_reply_identity_permissions")
            db.executemany(
                "INSERT INTO public_reply_identity_permissions(identity_name,enabled) VALUES(?,?)",
                [(name, int(grant)) for name, grant in permissions.items()],
            )
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "public_reply.settings_updated",
                    source,
                    json.dumps(
                        {"fields": sorted(encoded), "identity_permissions": len(permissions)},
                        separators=(",", ":"),
                    ),
                ),
            )

        await self.database.admin_write(write)

    async def record_public_reply_rejection(
        self,
        identity_name: str,
        client_id: int,
        ticket_id: int,
        occurred_at: datetime,
        *,
        reason_code: str,
    ) -> None:
        """Persist a fixed-vocabulary rejection without request content or IDs in a response."""
        if reason_code not in _PUBLIC_REPLY_REASONS:
            raise ValueError("Invalid public reply rate reason.")
        if (
            isinstance(client_id, bool)
            or not isinstance(client_id, int)
            or client_id < 0
            or client_id > _SQLITE_INTEGER_MAX
            or isinstance(ticket_id, bool)
            or not isinstance(ticket_id, int)
            or ticket_id <= 0
            or ticket_id > _SQLITE_INTEGER_MAX
            or not isinstance(identity_name, str)
            or not identity_name
            or occurred_at.tzinfo is None
            or occurred_at.utcoffset() is None
        ):
            raise ValueError("Invalid public reply rate event.")
        stamp = _utc_text(occurred_at)
        await self.database.admin_write(
            lambda db: db.execute(
                "INSERT INTO public_reply_rate_events(identity_name,client_id,ticket_id,"
                "occurred_at_utc,decision,reason_code) VALUES(?,?,?,?,?,?)",
                (identity_name, client_id, ticket_id, stamp, "rejected", reason_code),
            )
        )

    async def evaluate_public_reply_rate(
        self,
        identity_name: str,
        client_id: int,
        ticket_id: int,
        occurred_at: datetime,
        *,
        ticket_cooldown_minutes: int,
        client_daily_limit: int,
    ) -> str | None:
        """Atomically record a rate gate decision; accepted means allowed, not delivered."""
        for value in (ticket_cooldown_minutes, client_daily_limit):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value <= 0
                or value > _SQLITE_INTEGER_MAX
            ):
                raise ValueError("Invalid public reply rate limit.")
        stamp = _utc_text(occurred_at)
        utc_now = occurred_at.astimezone(UTC)
        cooldown_boundary, cooldown_saturated = _subtract_utc_minutes(
            utc_now, ticket_cooldown_minutes
        )
        cooldown_start = _utc_text(cooldown_boundary)
        day_start = utc_now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        day_end = utc_now.replace(hour=23, minute=59, second=59, microsecond=999999).isoformat()
        if (
            not isinstance(identity_name, str)
            or not identity_name
            or isinstance(client_id, bool)
            or not isinstance(client_id, int)
            or client_id < 0
            or client_id > _SQLITE_INTEGER_MAX
            or isinstance(ticket_id, bool)
            or not isinstance(ticket_id, int)
            or ticket_id <= 0
            or ticket_id > _SQLITE_INTEGER_MAX
        ):
            raise ValueError("Invalid public reply rate scope.")

        def write(db: sqlite3.Connection) -> str | None:
            future_ticket_event = db.execute(
                "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                "AND ticket_id=? AND occurred_at_utc>? LIMIT 1",
                (ticket_id, stamp),
            ).fetchone()
            if cooldown_saturated:
                ticket_recent = db.execute(
                    "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                    "AND ticket_id=? AND occurred_at_utc>=? AND occurred_at_utc<=? LIMIT 1",
                    (ticket_id, cooldown_start, stamp),
                ).fetchone()
            else:
                ticket_recent = db.execute(
                    "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                    "AND ticket_id=? AND occurred_at_utc>? AND occurred_at_utc<=? LIMIT 1",
                    (ticket_id, cooldown_start, stamp),
                ).fetchone()
            # A future accepted timestamp indicates a clock rewind; fail closed until
            # wall time catches up instead of allowing a second event for that ticket.
            reason: str | None = None
            if future_ticket_event is not None or ticket_recent is not None:
                reason = "ticket_cooldown"
            else:
                daily_count = int(
                    db.execute(
                        "SELECT count(*) FROM public_reply_rate_events "
                        "WHERE decision='accepted' AND client_id=? "
                        "AND occurred_at_utc>=? AND occurred_at_utc<=?",
                        (client_id, day_start, day_end),
                    ).fetchone()[0]
                )
                reason = "client_daily_limit" if daily_count >= client_daily_limit else None
            db.execute(
                "INSERT INTO public_reply_rate_events(identity_name,client_id,ticket_id,"
                "occurred_at_utc,decision,reason_code) VALUES(?,?,?,?,?,?)",
                (
                    identity_name,
                    client_id,
                    ticket_id,
                    stamp,
                    "rejected" if reason else "accepted",
                    reason,
                ),
            )
            return reason

        return await self.database.admin_write(write)

    async def claim_public_reply(
        self,
        identity_name: str,
        operation_id: str,
        payload_hash: str,
        client_id: int,
        ticket_id: int,
        trigger_reply_id: int,
        occurred_at: datetime,
        *,
        ticket_cooldown_minutes: int,
        client_daily_limit: int,
        company_signature: str,
    ) -> PublicReplyClaim:
        """Atomically reserve an operation, its source reply and its rate-limit slot.

        The caller supplies a digest of its validated arguments; message text itself is
        never persisted here. A zero trigger ID means the complete upstream reply list
        was verified empty. Claims survive restart so a POST with an uncertain outcome
        cannot release the source reply to a different operation or identity.
        """
        for value in (ticket_cooldown_minutes, client_daily_limit):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value <= 0
                or value > _SQLITE_INTEGER_MAX
            ):
                raise ValueError("Invalid public reply rate limit.")
        if (
            not isinstance(identity_name, str)
            or not identity_name
            or not isinstance(operation_id, str)
            or not operation_id
            or not isinstance(payload_hash, str)
            or len(payload_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in payload_hash)
            or isinstance(client_id, bool)
            or not isinstance(client_id, int)
            or client_id < 0
            or client_id > _SQLITE_INTEGER_MAX
            or not isinstance(company_signature, str)
            or not company_signature.strip()
            or any(
                ord(character) < 32 or 127 <= ord(character) < 160
                for character in company_signature
            )
            or isinstance(ticket_id, bool)
            or not isinstance(ticket_id, int)
            or ticket_id <= 0
            or ticket_id > _SQLITE_INTEGER_MAX
            or isinstance(trigger_reply_id, bool)
            or not isinstance(trigger_reply_id, int)
            or trigger_reply_id < 0
            or trigger_reply_id > _SQLITE_INTEGER_MAX
        ):
            raise ValueError("Invalid public reply claim.")

        stamp = _utc_text(occurred_at)
        now = occurred_at.astimezone(UTC)
        cooldown_boundary, cooldown_saturated = _subtract_utc_minutes(now, ticket_cooldown_minutes)
        cooldown_start = _utc_text(cooldown_boundary)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        day_end = now.replace(hour=23, minute=59, second=59, microsecond=999999).isoformat()

        def write(db: sqlite3.Connection) -> PublicReplyClaim:
            reason: str | None = None
            prior = db.execute(
                "SELECT payload_hash,client_id,ticket_id,trigger_reply_id,status,reply_id,"
                "company_signature "
                "FROM public_reply_claims WHERE identity_name=? AND operation_id=?",
                (identity_name, operation_id),
            ).fetchone()
            if prior is not None:
                if (
                    prior[0] != payload_hash
                    or int(prior[1]) != client_id
                    or int(prior[2]) != ticket_id
                ):
                    return PublicReplyClaim("mismatch")
                return PublicReplyClaim(
                    "existing",
                    reply_id=prior[5],
                    trigger_reply_id=int(prior[3]),
                    company_signature=str(prior[6]),
                )

            unresolved = db.execute(
                "SELECT 1 FROM public_reply_claims WHERE ticket_id=? AND status='pending' LIMIT 1",
                (ticket_id,),
            ).fetchone()
            upstream_operation = db.execute(
                "SELECT 1 FROM operations WHERE ticket_id=? AND tool='send_public_reply' "
                "AND status IN ('pending','unknown') AND NOT (identity=? AND operation_id=?) "
                "LIMIT 1",
                (ticket_id, identity_name, operation_id),
            ).fetchone()
            if unresolved is not None or upstream_operation is not None:
                reason = "operation_in_progress"
                self._insert_public_reply_rate_event(
                    db, identity_name, operation_id, client_id, ticket_id, stamp, reason
                )
                return PublicReplyClaim("rejected", reason)

            used_source = db.execute(
                "SELECT 1 FROM public_reply_claims WHERE ticket_id=? AND trigger_reply_id=? "
                "LIMIT 1",
                (ticket_id, trigger_reply_id),
            ).fetchone()
            if used_source is not None:
                reason = "source_already_claimed"
                self._insert_public_reply_rate_event(
                    db, identity_name, operation_id, client_id, ticket_id, stamp, reason
                )
                return PublicReplyClaim("rejected", reason)

            future_ticket_event = db.execute(
                "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                "AND ticket_id=? AND occurred_at_utc>? LIMIT 1",
                (ticket_id, stamp),
            ).fetchone()
            if cooldown_saturated:
                ticket_recent = db.execute(
                    "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                    "AND ticket_id=? AND occurred_at_utc>=? AND occurred_at_utc<=? LIMIT 1",
                    (ticket_id, cooldown_start, stamp),
                ).fetchone()
            else:
                ticket_recent = db.execute(
                    "SELECT 1 FROM public_reply_rate_events WHERE decision='accepted' "
                    "AND ticket_id=? AND occurred_at_utc>? AND occurred_at_utc<=? LIMIT 1",
                    (ticket_id, cooldown_start, stamp),
                ).fetchone()
            if future_ticket_event is not None or ticket_recent is not None:
                reason = "ticket_cooldown"
            else:
                daily_count = int(
                    db.execute(
                        "SELECT count(*) FROM public_reply_rate_events "
                        "WHERE decision='accepted' AND client_id=? "
                        "AND occurred_at_utc>=? AND occurred_at_utc<=?",
                        (client_id, day_start, day_end),
                    ).fetchone()[0]
                )
                reason = "client_daily_limit" if daily_count >= client_daily_limit else None

            if reason is not None:
                self._insert_public_reply_rate_event(
                    db, identity_name, operation_id, client_id, ticket_id, stamp, reason
                )
                return PublicReplyClaim("rejected", reason)

            db.execute(
                "INSERT INTO public_reply_claims(identity_name,operation_id,payload_hash,"
                "client_id,ticket_id,trigger_reply_id,company_signature,status,created_at_utc) "
                "VALUES(?,?,?,?,?,?,?,'pending',?)",
                (
                    identity_name,
                    operation_id,
                    payload_hash,
                    client_id,
                    ticket_id,
                    trigger_reply_id,
                    company_signature,
                    stamp,
                ),
            )
            self._insert_public_reply_rate_event(
                db, identity_name, operation_id, client_id, ticket_id, stamp, None
            )
            return PublicReplyClaim(
                "claimed",
                trigger_reply_id=trigger_reply_id,
                company_signature=company_signature,
            )

        return await self.database.admin_write(write)

    async def find_public_reply_claim(
        self, identity_name: str, operation_id: str, payload_hash: str, ticket_id: int
    ) -> PublicReplyClaim | None:
        """Find this operation's original source before evaluating a changed latest reply."""
        row = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT payload_hash,ticket_id,reply_id,trigger_reply_id,company_signature "
                "FROM public_reply_claims "
                "WHERE identity_name=? AND operation_id=?",
                (identity_name, operation_id),
            ).fetchone()
        )
        if row is None:
            return None
        if row[0] != payload_hash or int(row[1]) != ticket_id:
            return PublicReplyClaim("mismatch")
        return PublicReplyClaim(
            "existing",
            reply_id=row[2],
            trigger_reply_id=int(row[3]),
            company_signature=str(row[4]),
        )

    @staticmethod
    def _insert_public_reply_rate_event(
        db: sqlite3.Connection,
        identity_name: str,
        operation_id: str,
        client_id: int,
        ticket_id: int,
        stamp: str,
        reason_code: str | None,
    ) -> None:
        db.execute(
            "INSERT INTO public_reply_rate_events(identity_name,operation_id,client_id,"
            "ticket_id,occurred_at_utc,decision,reason_code) VALUES(?,?,?,?,?,?,?)",
            (
                identity_name,
                operation_id,
                client_id,
                ticket_id,
                stamp,
                "rejected" if reason_code else "accepted",
                reason_code,
            ),
        )

    async def complete_public_reply_claim(
        self, identity_name: str, operation_id: str, reply_id: int
    ) -> bool:
        """Mark a claim complete only after the public reply was verified by rereading."""
        if (
            isinstance(reply_id, bool)
            or not isinstance(reply_id, int)
            or reply_id <= 0
            or reply_id > _SQLITE_INTEGER_MAX
        ):
            raise ValueError("Invalid public reply ID.")

        def write(db: sqlite3.Connection) -> bool:
            cursor = db.execute(
                "UPDATE public_reply_claims SET status='succeeded',reply_id=? "
                "WHERE identity_name=? AND operation_id=? AND status='pending'",
                (reply_id, identity_name, operation_id),
            )
            return cursor.rowcount == 1

        return await self.database.admin_write(write)

    async def release_public_reply_claim(self, identity_name: str, operation_id: str) -> bool:
        """Release a claim only after the caller proves no write step was reserved."""

        def write(db: sqlite3.Connection) -> bool:
            row = db.execute(
                "SELECT ticket_id FROM public_reply_claims WHERE identity_name=? "
                "AND operation_id=? AND status='pending'",
                (identity_name, operation_id),
            ).fetchone()
            if row is None:
                return False
            operation = db.execute(
                "SELECT 1 FROM operations WHERE identity=? AND operation_id=? "
                "AND status IN ('pending','unknown','succeeded') LIMIT 1",
                (identity_name, operation_id),
            ).fetchone()
            if operation is not None:
                return False
            db.execute(
                "DELETE FROM public_reply_rate_events WHERE identity_name=? AND operation_id=? "
                "AND decision='accepted'",
                (identity_name, operation_id),
            )
            db.execute(
                "DELETE FROM public_reply_claims WHERE identity_name=? AND operation_id=? "
                "AND status='pending'",
                (identity_name, operation_id),
            )
            return True

        return await self.database.admin_write(write)

    async def public_reply_is_own_reply(self, ticket_id: int, reply_id: int) -> bool:
        """Check durable reply IDs from previously verified MCP sends."""
        return await self.database.admin_read(
            lambda db: (
                db.execute(
                    "SELECT 1 FROM public_reply_claims WHERE ticket_id=? AND reply_id=? "
                    "AND status='succeeded' LIMIT 1",
                    (ticket_id, reply_id),
                ).fetchone()
                is not None
            )
        )

    async def runtime_generation(
        self,
        boot_settings: Settings,
        boot_environment: Mapping[str, str],
        *,
        settings_override: Mapping[str, object] | None = None,
        api_key_override: str | None = None,
    ) -> tuple[Settings, dict[str, str]]:
        """Read, validate and decrypt one consistent set of values for a runtime generation."""

        def read_generation(
            db: sqlite3.Connection,
        ) -> tuple[
            sqlite3.Row | None,
            list[sqlite3.Row],
            list[sqlite3.Row],
            list[sqlite3.Row],
        ]:
            complete = db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_complete'"
            ).fetchone()
            settings_rows = db.execute(
                "SELECT key,value_json FROM mcp_settings WHERE key NOT IN "
                "('legacy_import_complete','legacy_import_staged')"
            ).fetchall()
            identity_rows = db.execute(
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,"
                "ticket_ids_json,agent_id,expires_at,allowed_tools_json,denied_tools_json "
                "FROM identities WHERE enabled=1 ORDER BY name"
            ).fetchall()
            secret_rows = db.execute(
                "SELECT key,identity_name,algorithm,version,key_id,nonce,ciphertext "
                "FROM mcp_secrets WHERE (identity_name IS NOT NULL "
                "AND key LIKE 'identity:%:itflow_api_key') OR key='itflow_api_key' "
                "ORDER BY identity_name"
            ).fetchall()
            return complete, settings_rows, identity_rows, secret_rows

        complete, settings_rows, identity_rows, secret_rows = await self.database.admin_read(
            read_generation
        )
        if complete is None:
            raise ConfigError(["MCP_IDENTITIES_FILE: one-way import is incomplete."])
        stored = {str(key): json.loads(value) for key, value in settings_rows}
        if settings_override is not None:
            stored.update(settings_override)
        identity_data: Mapping[str, object] = {
            "identity": [
                {
                    "name": row[0],
                    "role": row[1],
                    "token_sha256": row[2],
                    "client_ids": json.loads(row[3]),
                    **({} if row[4] is None else {"project_ids": json.loads(row[4])}),
                    **({} if row[5] is None else {"ticket_ids": json.loads(row[5])}),
                    **({} if not row[6] else {"agent_id": row[6]}),
                    **({} if not row[7] else {"expires_at": row[7]}),
                    **({} if not row[8] else {"allowed_tools": json.loads(row[8])}),
                    **({} if not row[9] else {"denied_tools": json.loads(row[9])}),
                }
                for row in identity_rows
            ]
        }
        api_key = api_key_override or boot_settings.itflow_api_key.reveal()
        values = {key: value.strip() for key, value in boot_environment.items()}
        values.pop("ITFLOW_API_KEY_FILE", None)
        values["ITFLOW_API_KEY"] = api_key
        values["ITFLOW_BASE_URL"] = self._stored_text(stored, "itflow_base_url")
        values["ITFLOW_HOST_HEADER"] = self._stored_text(stored, "itflow_host_header")
        values["MCP_READ_ONLY"] = str(
            boot_settings.read_only or self._stored_bool(stored, "read_only")
        ).lower()

        ceiling_clients = boot_settings.allowed_client_ids
        panel_clients = self._stored_int_set(stored, "allowed_client_ids", minimum=0)
        if not panel_clients or not panel_clients.issubset(ceiling_clients):
            raise ConfigError(["MCP_ALLOWED_CLIENT_IDS: stored panel subset exceeds server.env."])
        values["MCP_ALLOWED_CLIENT_IDS"] = ",".join(
            map(str, sorted(panel_clients & ceiling_clients))
        )

        panel_projects = self._stored_optional_int_set(stored, "allowed_project_ids", minimum=1)
        if boot_settings.allowed_project_ids is not None:
            if panel_projects is None or not panel_projects.issubset(
                boot_settings.allowed_project_ids
            ):
                raise ConfigError(
                    ["MCP_ALLOWED_PROJECT_IDS: stored panel subset exceeds server.env."]
                )
            panel_projects = panel_projects & boot_settings.allowed_project_ids
        if panel_projects is None:
            values.pop("MCP_ALLOWED_PROJECT_IDS", None)
        else:
            values["MCP_ALLOWED_PROJECT_IDS"] = ",".join(map(str, sorted(panel_projects)))

        panel_sources = self._stored_text_list(stored, "allowed_sources")
        try:
            parsed_sources = tuple(
                ipaddress.ip_network(item, strict=True) for item in panel_sources
            )
        except ValueError:
            raise ConfigError(["MCP_ALLOWED_SOURCES: stored panel subset is invalid."]) from None
        if not parsed_sources:
            raise ConfigError(["MCP_ALLOWED_SOURCES: stored panel subset must not be empty."])
        if boot_settings.allowed_sources and any(
            not any(
                (
                    isinstance(source, ipaddress.IPv4Network)
                    and isinstance(ceiling, ipaddress.IPv4Network)
                    and source.subnet_of(ceiling)
                )
                or (
                    isinstance(source, ipaddress.IPv6Network)
                    and isinstance(ceiling, ipaddress.IPv6Network)
                    and source.subnet_of(ceiling)
                )
                for ceiling in boot_settings.allowed_sources
            )
            for source in parsed_sources
        ):
            raise ConfigError(["MCP_ALLOWED_SOURCES: stored panel subset exceeds server.env."])
        values["MCP_ALLOWED_SOURCES"] = ",".join(map(str, parsed_sources))
        file_checks = {
            "ITFLOW_CA_FILE": boot_settings.itflow_ca_file is not None,
            "MCP_DB_PATH": True,
            "MCP_TLS_CERT_FILE": boot_settings.tls_cert_file is not None,
            "MCP_TLS_KEY_FILE": boot_settings.tls_key_file is not None,
            "MCP_TLS_KEY_FILE:permissions": True,
        }
        settings = validate_settings_mapping(
            values,
            identity_data,
            api_key,
            file_checks,
        )
        identity_api_keys: dict[str, str] = {}
        for row in secret_rows:
            key, identity_name = row[0], row[1]
            if key == "itflow_api_key" and identity_name is None:
                if api_key_override is None:
                    api_key = decrypt_secret(
                        self.secret_key,
                        "itflow_api_key",
                        "primary",
                        (row[2], row[3], row[4], row[5], row[6]),
                    )
                continue
            if (
                not isinstance(identity_name, str)
                or key != f"identity:{identity_name}:itflow_api_key"
            ):
                raise ConfigError(["MCP_SECRET_KEY: identity secret metadata is invalid."])
            identity_api_keys[identity_name] = decrypt_secret(
                self.secret_key,
                "itflow_api_key",
                identity_name,
                (row[2], row[3], row[4], row[5], row[6]),
            )
        if api_key != settings.itflow_api_key.reveal():
            from dataclasses import replace

            from ..config import Secret

            settings = replace(settings, itflow_api_key=Secret(api_key))
        return settings, identity_api_keys

    async def runtime_settings(
        self,
        boot_settings: Settings,
        boot_environment: Mapping[str, str],
    ) -> Settings:
        """Return the settings component of one complete runtime generation."""
        settings, _ = await self.runtime_generation(boot_settings, boot_environment)
        return settings

    async def reload_into(
        self,
        snapshot: SettingsSnapshot | RuntimeSnapshot,
        boot_settings: Settings,
        boot_environment: Mapping[str, str],
    ) -> int:
        """Validate the complete database generation before atomically publishing it."""
        candidate, identity_api_keys = await self.runtime_generation(
            boot_settings, boot_environment
        )
        from ..runtime import RuntimeSnapshot

        if isinstance(snapshot, RuntimeSnapshot):
            return await snapshot.replace(candidate, identity_api_keys)
        return snapshot.replace(candidate)

    async def reload(self) -> int:
        """Reload the configured runtime snapshot after a committed settings transaction."""
        if self.snapshot is None or self.boot_settings is None or self.boot_environment is None:
            raise RuntimeError("Administration reload is not attached to a running server.")
        return await self.reload_into(self.snapshot, self.boot_settings, self.boot_environment)

    @staticmethod
    def _stored_text(values: Mapping[str, object], key: str) -> str:
        value = values.get(key)
        if not isinstance(value, str):
            raise ConfigError([f"SQLite setting {key} is invalid."])
        return value

    @staticmethod
    def _stored_bool(values: Mapping[str, object], key: str) -> bool:
        value = values.get(key)
        if not isinstance(value, bool):
            raise ConfigError([f"SQLite setting {key} is invalid."])
        return value

    @staticmethod
    def _stored_text_list(values: Mapping[str, object], key: str) -> list[str]:
        value = values.get(key)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ConfigError([f"SQLite setting {key} is invalid."])
        return value

    @classmethod
    def _stored_int_set(
        cls, values: Mapping[str, object], key: str, *, minimum: int
    ) -> frozenset[int]:
        result = cls._stored_optional_int_set(values, key, minimum=minimum)
        if result is None:
            raise ConfigError([f"SQLite setting {key} is invalid."])
        return result

    @staticmethod
    def _stored_optional_int_set(
        values: Mapping[str, object], key: str, *, minimum: int
    ) -> frozenset[int] | None:
        value = values.get(key)
        if value is None:
            return None
        if not isinstance(value, list) or any(
            not isinstance(item, int) or isinstance(item, bool) or item < minimum for item in value
        ):
            raise ConfigError([f"SQLite setting {key} is invalid."])
        return frozenset(value)

    async def load_secret(self, key: str, *, identity_name: str | None = None) -> str:
        stored_key = f"identity:{identity_name}:{key}" if identity_name else key
        row = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT algorithm,version,key_id,nonce,ciphertext,identity_name "
                "FROM mcp_secrets WHERE key=?",
                (stored_key,),
            ).fetchone()
        )
        if row is None:
            raise ConfigError(["MCP_SECRET_KEY: required secret is missing from SQLite."])
        if identity_name is not None and row[5] != identity_name:
            raise ConfigError(["MCP_SECRET_KEY: secret envelope cannot be decrypted."])
        row_key = identity_name if identity_name is not None else "primary"
        return decrypt_secret(self.secret_key, key, row_key, tuple(row[:5]))

    async def health_sources(self) -> dict[str, str]:
        """Report only whether effective connection values come from SQLite or the environment."""
        sources = await self.database.admin_read(
            lambda db: (
                db.execute(
                    "SELECT key FROM mcp_settings WHERE key IN "
                    "('legacy_import_complete','itflow_base_url','itflow_host_header')"
                ).fetchall(),
                db.execute(
                    "SELECT 1 FROM mcp_secrets WHERE key='itflow_api_key' AND identity_name IS NULL"
                ).fetchone(),
            )
        )
        setting_keys = {str(row[0]) for row in sources[0]}
        migrated = "legacy_import_complete" in setting_keys
        return {
            "itflow_api_key_source": "mcp_secrets" if sources[1] is not None else "server.env",
            "itflow_base_url_source": (
                "mcp_settings" if migrated and "itflow_base_url" in setting_keys else "server.env"
            ),
            "itflow_host_header_source": (
                "mcp_settings"
                if migrated and "itflow_host_header" in setting_keys
                else "server.env"
            ),
        }

    async def load_identity_api_keys(self) -> dict[str, str]:
        """Decrypt each configured identity key for one atomic runtime generation."""
        rows = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT key,identity_name,algorithm,version,key_id,nonce,ciphertext "
                "FROM mcp_secrets WHERE identity_name IS NOT NULL "
                "AND key LIKE 'identity:%:itflow_api_key' ORDER BY identity_name"
            ).fetchall()
        )
        result: dict[str, str] = {}
        for row in rows:
            key, identity_name = row[0], row[1]
            if (
                not isinstance(identity_name, str)
                or key != f"identity:{identity_name}:itflow_api_key"
            ):
                raise ConfigError(["MCP_SECRET_KEY: identity secret metadata is invalid."])
            result[identity_name] = decrypt_secret(
                self.secret_key,
                "itflow_api_key",
                identity_name,
                (row[2], row[3], row[4], row[5], row[6]),
            )
        return result

    async def store_identity_api_key(
        self,
        identity_name: str,
        value: str,
        expires_at: str | None = None,
        *,
        actor: str | None = None,
        source: str | None = None,
    ) -> None:
        """Store an encrypted per-identity key; callers must not hold the transaction over I/O."""
        envelope = encrypt_secret(self.secret_key, "itflow_api_key", identity_name, value)

        def write(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO mcp_secrets(key,identity_name,expires_at,algorithm,version,key_id,"
                "nonce,ciphertext) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                "identity_name=excluded.identity_name,expires_at=excluded.expires_at,"
                "algorithm=excluded.algorithm,version=excluded.version,key_id=excluded.key_id,"
                "nonce=excluded.nonce,ciphertext=excluded.ciphertext",
                (f"identity:{identity_name}:itflow_api_key", identity_name, expires_at, *envelope),
            )
            if actor is not None and source is not None:
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        datetime.now(UTC).isoformat(),
                        actor,
                        "identity.api_key_rotated",
                        source,
                        json.dumps({"name": identity_name}, separators=(",", ":")),
                    ),
                )

        await self.database.admin_write(write)

    async def validate_settings_proposal(
        self, proposal: Mapping[str, object]
    ) -> tuple[dict[str, object], str | None, Settings]:
        """Validate editable settings with the startup loader and its environment ceilings."""
        if self.boot_settings is None or self.boot_environment is None:
            raise RuntimeError("Administration reload is not attached to a running server.")
        allowed = {
            "read_only",
            "allowed_client_ids",
            "allowed_project_ids",
            "allowed_sources",
            "itflow_base_url",
            "itflow_host_header",
        }
        if set(proposal) - {*allowed, "itflow_api_key"}:
            raise ConfigError(["Settings request contains unsupported fields."])
        values = await self.load_settings_mapping()
        for key, value in proposal.items():
            if key == "itflow_api_key":
                if value is not None and (not isinstance(value, str) or not value):
                    raise ConfigError(["ITFLOW_API_KEY: invalid value."])
                continue
            valid_type = (
                isinstance(value, bool)
                if key == "read_only"
                else isinstance(value, str)
                if key in {"itflow_base_url", "itflow_host_header"}
                else (value is None or isinstance(value, list))
                if key == "allowed_project_ids"
                else isinstance(value, list)
            )
            if (
                not valid_type
                or (
                    isinstance(value, list)
                    and key in {"allowed_client_ids", "allowed_project_ids"}
                    and any(not isinstance(item, int) or isinstance(item, bool) for item in value)
                )
                or (
                    key == "allowed_sources"
                    and isinstance(value, list)
                    and any(not isinstance(item, str) for item in value)
                )
            ):
                raise ConfigError([f"{key}: invalid value."])
            values[key] = value
        if self.boot_settings.read_only and values.get("read_only") is False:
            raise ConfigError(["MCP_READ_ONLY: server.env requires read-only mode."])
        current = await self.load_settings_mapping()
        url_changed = values.get("itflow_base_url") != current.get("itflow_base_url")
        supplied_key = proposal.get("itflow_api_key")
        if url_changed and (not isinstance(supplied_key, str) or not supplied_key):
            raise ConfigError(["ITFLOW_API_KEY: required when changing ITFLOW_BASE_URL."])
        settings, _ = await self.runtime_generation(
            self.boot_settings,
            self.boot_environment,
            settings_override=values,
            api_key_override=supplied_key if isinstance(supplied_key, str) else None,
        )
        return values, supplied_key if isinstance(supplied_key, str) else None, settings

    async def save_settings_proposal(
        self, values: Mapping[str, object], api_key: str | None, actor: str, source: str
    ) -> None:
        """Commit settings, an optional encrypted API key, and audit as one transaction."""
        envelope = (
            encrypt_secret(self.secret_key, "itflow_api_key", "primary", api_key)
            if api_key is not None
            else None
        )
        timestamp = datetime.now(UTC).isoformat()

        def write(db: sqlite3.Connection) -> None:
            for key, value in values.items():
                db.execute(
                    "INSERT INTO mcp_settings(key,value_json) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                    (key, json.dumps(value, separators=(",", ":"))),
                )
            if envelope is not None:
                db.execute(
                    "INSERT INTO mcp_secrets(key,identity_name,algorithm,version,key_id,nonce,"
                    "ciphertext) VALUES('itflow_api_key',NULL,?,?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET algorithm=excluded.algorithm,"
                    "version=excluded.version,key_id=excluded.key_id,nonce=excluded.nonce,"
                    "ciphertext=excluded.ciphertext",
                    envelope,
                )
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "settings.updated",
                    source,
                    json.dumps({"fields": sorted(values)}, separators=(",", ":")),
                ),
            )

        await self.database.admin_write(write)

    async def rotate_secret_key(self, new_master: bytes) -> int:
        """Re-encrypt every recoverable secret atomically and adopt the new key."""

        def rotate(db: sqlite3.Connection) -> int:
            rows = db.execute(
                "SELECT key,identity_name,algorithm,version,key_id,nonce,ciphertext "
                "FROM mcp_secrets"
            ).fetchall()
            replacements: list[tuple[tuple[str, int, str, bytes, bytes], str]] = []
            for row in rows:
                stored_key, identity_name = row[0], row[1]
                secret_type = stored_key.rsplit(":", 1)[-1] if identity_name else stored_key
                row_key = str(identity_name) if identity_name else "primary"
                clear = decrypt_secret(self.secret_key, secret_type, row_key, tuple(row[2:]))
                replacements.append(
                    (encrypt_secret(new_master, secret_type, row_key, clear), stored_key)
                )
            for envelope, stored_key in replacements:
                db.execute(
                    "UPDATE mcp_secrets SET algorithm=?,version=?,key_id=?,nonce=?,ciphertext=? "
                    "WHERE key=?",
                    (*envelope, stored_key),
                )
            return len(replacements)

        count = await self.database.admin_write(rotate)
        self.secret_key = new_master
        return count

    async def create_identity(
        self,
        name: str,
        role: str,
        client_ids: list[int],
        project_ids: list[int] | None,
        ticket_ids: list[int] | None,
        actor: str,
        source: str,
        *,
        expires_in_days: int | None = DEFAULT_TOKEN_DAYS,
        allowed_tools: list[str] | None = None,
        denied_tools: list[str] | None = None,
        allowed_credential_scopes: list[tuple[int, int]] | None = None,
    ) -> str:
        """Create an identity and atomically store only its token fingerprint."""
        from ..config import expiry_from_days, hash_token

        token = secrets.token_urlsafe(32)
        digest = hash_token(token)
        # The stable agent id is minted here, in the same transaction as the identity,
        # so an identity can never exist without one.
        agent_id = secrets.token_bytes(16).hex()
        timestamp = datetime.now(UTC).isoformat()
        expires_at = expiry_from_days(expires_in_days)

        def write(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO identities(name,role,token_sha256,client_ids_json,project_ids_json,"
                "ticket_ids_json,agent_id,expires_at,allowed_tools_json,denied_tools_json,"
                "allowed_credential_scopes_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    name,
                    role,
                    digest,
                    json.dumps(client_ids),
                    None if project_ids is None else json.dumps(project_ids),
                    None if ticket_ids is None else json.dumps(ticket_ids),
                    agent_id,
                    expires_at,
                    None if allowed_tools is None else json.dumps(allowed_tools),
                    None if not denied_tools else json.dumps(denied_tools),
                    None
                    if not allowed_credential_scopes
                    else json.dumps(allowed_credential_scopes),
                ),
            )
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "identity.created",
                    source,
                    json.dumps(
                        {
                            "name": name,
                            "role": role,
                            "agent_id": agent_id,
                            "expires_at": expires_at,
                            # The lists go in the audit because narrowing a tool set is a
                            # security decision, and the only record of who narrowed it is
                            # this row.
                            "allowed_tools": allowed_tools,
                            "denied_tools": denied_tools or None,
                            "allowed_credential_scopes": allowed_credential_scopes or None,
                        },
                        separators=(",", ":"),
                    ),
                ),
            )

        await self.database.admin_write(write)
        return token

    async def revoke_identity(self, name: str, actor: str, source: str) -> bool:
        """Disable an identity and write a redacted audit event atomically."""
        timestamp = datetime.now(UTC).isoformat()

        def write(db: sqlite3.Connection) -> bool:
            cursor = db.execute(
                "UPDATE identities SET enabled=0 WHERE name=? AND enabled=1", (name,)
            )
            if cursor.rowcount != 1:
                return False
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "identity.revoked",
                    source,
                    json.dumps({"name": name}, separators=(",", ":")),
                ),
            )
            return True

        return await self.database.admin_write(write)

    async def update_identity(
        self,
        name: str,
        *,
        role: str,
        client_ids: list[int],
        project_ids: list[int] | None,
        ticket_ids: list[int] | None,
        allowed_tools: list[str] | None,
        denied_tools: list[str] | None,
        allowed_credential_scopes: list[tuple[int, int]] | None,
        actor: str,
        source: str,
    ) -> bool:
        """Change an existing identity's role, scopes and tool lists in one write (I07).

        Until now the only way to change a scope was to revoke the agent and enrol it
        again, which threw away its ``agent_id`` and so its history, for a typo in a
        project list. What this does **not** touch is deliberate and is the reason it is
        safe: the token, its expiry and the stable ``agent_id`` are untouched, so the
        agent keeps working with the credential it already has and keeps being the same
        agent in the audit.

        Returns False when there is no such identity, so a caller cannot read a silent
        no-op as a change. The before and after both go in the audit, because "who
        widened this agent's scope and when" is the question somebody will ask later.
        """
        timestamp = datetime.now(UTC).isoformat()

        def write(db: sqlite3.Connection) -> bool:
            before = db.execute(
                "SELECT role,client_ids_json,project_ids_json,ticket_ids_json,"
                "allowed_tools_json,denied_tools_json,agent_id,allowed_credential_scopes_json "
                "FROM identities WHERE name=?",
                (name,),
            ).fetchone()
            if before is None:
                return False
            cursor = db.execute(
                "UPDATE identities SET role=?,client_ids_json=?,project_ids_json=?,"
                "ticket_ids_json=?,allowed_tools_json=?,denied_tools_json=?,"
                "allowed_credential_scopes_json=? WHERE name=?",
                (
                    role,
                    json.dumps(client_ids),
                    None if project_ids is None else json.dumps(project_ids),
                    None if ticket_ids is None else json.dumps(ticket_ids),
                    None if allowed_tools is None else json.dumps(allowed_tools),
                    None if not denied_tools else json.dumps(denied_tools),
                    (
                        before[7]
                        if allowed_credential_scopes is None
                        else None
                        if not allowed_credential_scopes
                        else json.dumps(allowed_credential_scopes)
                    ),
                    name,
                ),
            )
            if cursor.rowcount != 1:
                return False
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "identity.updated",
                    source,
                    json.dumps(
                        {
                            "name": name,
                            "agent_id": before[6],
                            "before": {
                                "role": before[0],
                                "client_ids": json.loads(before[1]),
                                "project_ids": json.loads(before[2]) if before[2] else None,
                                "ticket_ids": json.loads(before[3]) if before[3] else None,
                                "allowed_tools": json.loads(before[4]) if before[4] else None,
                                "denied_tools": json.loads(before[5]) if before[5] else None,
                                "allowed_credential_scopes": json.loads(before[7])
                                if before[7]
                                else None,
                            },
                            "after": {
                                "role": role,
                                "client_ids": client_ids,
                                "project_ids": project_ids,
                                "ticket_ids": ticket_ids,
                                "allowed_tools": allowed_tools,
                                "denied_tools": denied_tools or None,
                                "allowed_credential_scopes": (
                                    json.loads(before[7]) if before[7] else None
                                )
                                if allowed_credential_scopes is None
                                else allowed_credential_scopes or None,
                            },
                        },
                        separators=(",", ":"),
                    ),
                ),
            )
            return True

        return await self.database.admin_write(write)

    async def reinstate_identity(self, name: str, actor: str, source: str) -> bool:
        """Bring a revoked identity back, atomically and audited (I05).

        Revocation used to be one-way: the only ``UPDATE identities SET enabled=`` in the
        code wrote ``0``. An operator who revoked the wrong agent had to create a new one
        under a new name, which breaks the agent's history for the sake of a typo.

        The stable ``agent_id`` is untouched, so the identity that comes back is the same
        identity, not a lookalike.
        """
        timestamp = datetime.now(UTC).isoformat()

        def write(db: sqlite3.Connection) -> bool:
            cursor = db.execute(
                "UPDATE identities SET enabled=1 WHERE name=? AND enabled=0", (name,)
            )
            if cursor.rowcount != 1:
                return False
            row = db.execute("SELECT agent_id FROM identities WHERE name=?", (name,)).fetchone()
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "identity.reinstated",
                    source,
                    json.dumps(
                        {"name": name, "agent_id": None if row is None else row[0]},
                        separators=(",", ":"),
                    ),
                ),
            )
            return True

        return await self.database.admin_write(write)

    async def rotate_identity_token(
        self,
        name: str,
        actor: str,
        source: str,
        *,
        expires_in_days: int | None = DEFAULT_TOKEN_DAYS,
    ) -> str | None:
        """Issue a new bearer token for an identity, keeping everything else (I04).

        What the panel could rotate until now was the per-identity **ITFlow API key**,
        which is a different secret entirely. The agent's own bearer token could not be
        replaced at all: the only way out was to revoke and enrol again under another
        name, losing the agent's audit history to a routine credential rotation.

        Only ``token_sha256`` and ``expires_at`` change. The name, the role, every scope and
        above all the
        stable ``agent_id`` stay as they were, so the rotation is invisible to anything
        that identifies the agent, and the old token stops working at the next reload.

        Returns the new token, or None when there is no such identity. The token is never
        written to the audit, not even its length.
        """
        from ..config import expiry_from_days, hash_token

        token = secrets.token_urlsafe(32)
        digest = hash_token(token)
        timestamp = datetime.now(UTC).isoformat()
        # A new secret on the old deadline is half a rotation: the clock restarts with it.
        expires_at = expiry_from_days(expires_in_days)

        def write(db: sqlite3.Connection) -> bool:
            cursor = db.execute(
                "UPDATE identities SET token_sha256=?,expires_at=? WHERE name=?",
                (digest, expires_at, name),
            )
            if cursor.rowcount != 1:
                return False
            row = db.execute("SELECT agent_id FROM identities WHERE name=?", (name,)).fetchone()
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "identity.token_rotated",
                    source,
                    json.dumps(
                        {
                            "name": name,
                            "agent_id": None if row is None else row[0],
                            "expires_at": expires_at,
                        },
                        separators=(",", ":"),
                    ),
                ),
            )
            return True

        if await self.database.admin_write(write):
            return token
        return None
