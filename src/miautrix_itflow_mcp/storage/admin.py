"""Versioned administration storage and authenticated encryption for recoverable secrets."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import os
import sqlite3
import tomllib
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..config import (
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
        await asyncio.to_thread(self._check_rename_targets, identities_path, None)
        staged = await self.database.admin_read(
            lambda db: db.execute(
                "SELECT value_json FROM mcp_settings WHERE key='legacy_import_staged'"
            ).fetchone()
        )
        if staged is not None:
            await asyncio.to_thread(self._finish_renames, identities_path, None)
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
        # The process API key remains process-owned. Legacy identities have no per-user key.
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
                    "INSERT INTO identities(name,role,token_sha256,client_ids_json,"
                    "project_ids_json,ticket_ids_json) VALUES(?,?,?,?,?,?)",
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
                    ),
                )
            for key, value in settings_rows.items():
                db.execute(
                    "INSERT INTO mcp_settings(key,value_json) VALUES(?,?)",
                    (key, json.dumps(value, separators=(",", ":"))),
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
            db.execute(
                "INSERT INTO mcp_settings(key,value_json) VALUES('legacy_import_staged','true')"
            )

        await self.database.admin_write(insert)
        await asyncio.to_thread(self._finish_renames, identities_path, None)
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
        await asyncio.to_thread(self._finish_renames, identities_path, None)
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
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,ticket_ids_json "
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

    async def runtime_generation(
        self,
        boot_settings: Settings,
        boot_environment: Mapping[str, str],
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
                "SELECT name,role,token_sha256,client_ids_json,project_ids_json,ticket_ids_json "
                "FROM identities WHERE enabled=1 ORDER BY name"
            ).fetchall()
            secret_rows = db.execute(
                "SELECT key,identity_name,algorithm,version,key_id,nonce,ciphertext "
                "FROM mcp_secrets WHERE identity_name IS NOT NULL "
                "AND key LIKE 'identity:%:itflow_api_key' ORDER BY identity_name"
            ).fetchall()
            return complete, settings_rows, identity_rows, secret_rows

        complete, settings_rows, identity_rows, secret_rows = await self.database.admin_read(
            read_generation
        )
        if complete is None:
            raise ConfigError(["MCP_IDENTITIES_FILE: one-way import is incomplete."])
        stored = {str(key): json.loads(value) for key, value in settings_rows}
        identity_data: Mapping[str, object] = {
            "identity": [
                {
                    "name": row[0],
                    "role": row[1],
                    "token_sha256": row[2],
                    "client_ids": json.loads(row[3]),
                    **({} if row[4] is None else {"project_ids": json.loads(row[4])}),
                    **({} if row[5] is None else {"ticket_ids": json.loads(row[5])}),
                }
                for row in identity_rows
            ]
        }
        api_key = boot_settings.itflow_api_key.reveal()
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
        self, identity_name: str, value: str, expires_at: str | None = None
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

        await self.database.admin_write(write)
