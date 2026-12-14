"""Administration storage uses fake legacy credentials and isolated SQLite files."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import sqlite3
import threading
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import ConfigError, SettingsSnapshot, load_settings
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage import admin as admin_module
from miautrix_itflow_mcp.storage.admin import AdminStorage, decrypt_secret, encrypt_secret
from miautrix_itflow_mcp.storage.database import MIGRATIONS_DIR

# Derived, not hard-coded: a new migration should not fail a test about an older one.
LATEST_SCHEMA = max(int(path.name[:3]) for path in MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))

FAKE_API_KEY = "FAKE-itflow-key-for-admin-storage-tests"
FAKE_TOKEN = "FAKE-reader-token-for-admin-storage-tests"
MASTER_KEY = base64.b64encode(b"FAKE-admin-storage-key-material-32b").decode("ascii")


def _legacy_inputs(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\n"
        'name="fake-reader"\n'
        'role="reader"\n'
        f'token_sha256="{hashlib.sha256(FAKE_TOKEN.encode()).hexdigest()}"\n'
        "client_ids=[0]\n",
        encoding="utf-8",
    )
    api_key = tmp_path / "itflow-key"
    api_key.write_text(FAKE_API_KEY, encoding="utf-8")
    database = tmp_path / "state.sqlite3"
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.invalid",
        "ITFLOW_HOST_HEADER": "itflow.invalid",
        "ITFLOW_API_KEY_FILE": str(api_key),
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "fake-reader",
        "MCP_ALLOWED_CLIENT_IDS": "0",
        "MCP_DB_PATH": str(database),
        "MCP_TRANSPORT": "http",
        "MCP_READ_ONLY": "false",
    }
    return environment, identities, api_key


@pytest.mark.anyio
async def test_import_verifies_encrypts_and_renames_legacy_sources(tmp_path: Path) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    await storage.import_legacy(settings, identities, key_file)

    renamed = await asyncio.to_thread(
        lambda: (
            not identities.exists()
            and Path(f"{identities}.migrated").is_file()
            and not key_file.exists()
            and Path(f"{key_file}.migrated").is_file()
        )
    )
    assert renamed
    assert (await storage.load_identity_mapping())["identity"][0]["name"] == "fake-reader"
    assert await asyncio.to_thread(lambda: Path(f"{key_file}.migrated").is_file())
    encrypted_key = await database.admin_read(
        lambda db: db.execute(
            "SELECT algorithm,version,key_id,nonce,ciphertext FROM mcp_secrets "
            "WHERE key='itflow_api_key' AND identity_name IS NULL"
        ).fetchone()
    )
    assert encrypted_key is not None
    assert (
        decrypt_secret(
            base64.b64decode(MASTER_KEY), "itflow_api_key", "primary", tuple(encrypted_key)
        )
        == FAKE_API_KEY
    )
    assert FAKE_API_KEY.encode() not in settings.db_path.read_bytes()
    assert await storage.health_sources() == {
        "itflow_api_key_source": "mcp_secrets",
        "itflow_base_url_source": "mcp_settings",
        "itflow_host_header_source": "mcp_settings",
    }
    assert (await storage.load_settings_mapping())["allowed_client_ids"] == [0]
    await storage.store_identity_api_key("fake-reader", "FAKE-per-identity-key", "2027-01-31")
    assert (
        await storage.load_secret("itflow_api_key", identity_name="fake-reader")
        == "FAKE-per-identity-key"
    )
    snapshot = SettingsSnapshot(settings)
    await database.admin_write(
        lambda db: db.execute("UPDATE mcp_settings SET value_json='true' WHERE key='read_only'")
    )
    generation = await storage.reload_into(snapshot, settings, environment)
    assert generation == 1 and snapshot.current().read_only
    await database.admin_write(
        lambda db: db.execute(
            "UPDATE mcp_settings SET value_json='[1]' WHERE key='allowed_client_ids'"
        )
    )
    with pytest.raises(ConfigError, match=r"exceeds server\.env"):
        await storage.reload_into(snapshot, settings, environment)
    assert snapshot.current().read_only and snapshot.current().allowed_client_ids == frozenset({0})
    with sqlite3.connect(settings.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA
        raw_database = settings.db_path.read_bytes()
        assert FAKE_API_KEY.encode() not in raw_database
        assert FAKE_TOKEN.encode() not in raw_database
        assert b"FAKE-per-identity-key" not in raw_database
        assert connection.execute(
            "SELECT identity_name,expires_at FROM mcp_secrets WHERE identity_name IS NOT NULL"
        ).fetchone() == ("fake-reader", "2027-01-31")
    await database.close()


@pytest.mark.anyio
async def test_existing_migrated_target_stops_before_database_or_source_changes(
    tmp_path: Path,
) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    await asyncio.to_thread(
        Path(f"{identities}.migrated").write_text, "operator-owned", encoding="utf-8"
    )
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    with pytest.raises(ConfigError, match=r"identities\.toml\.migrated"):
        await storage.import_legacy(settings, identities, key_file)
    assert identities.is_file() and key_file.is_file()
    rows = await database.admin_read(
        lambda db: db.execute("SELECT count(*) FROM identities").fetchone()[0]
    )
    assert rows == 0
    await database.close()


@pytest.mark.anyio
async def test_failed_identity_verification_preserves_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    original = admin_module.validate_identity_mapping
    monkeypatch.setattr(
        admin_module,
        "validate_identity_mapping",
        lambda data: ((), (), ("MCP_IDENTITIES_FILE: invalid imported identity.",)),
    )
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    with pytest.raises(ConfigError, match="MCP_IDENTITIES_FILE"):
        await storage.import_legacy(settings, identities, key_file)
    assert identities.is_file() and key_file.is_file()
    counts = await database.admin_read(
        lambda db: (
            db.execute("SELECT count(*) FROM identities").fetchone()[0],
            db.execute("SELECT count(*) FROM mcp_secrets").fetchone()[0],
        )
    )
    assert counts == (0, 0)
    monkeypatch.setattr(admin_module, "validate_identity_mapping", original)
    await storage.import_legacy(settings, identities, key_file)
    await database.close()


@pytest.mark.anyio
async def test_corrupt_import_verification_rolls_back_and_keeps_sources(tmp_path: Path) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    await database.admin_write(
        lambda db: db.execute(
            "CREATE TRIGGER corrupt_imported_identity AFTER INSERT ON identities "
            "BEGIN UPDATE identities SET token_sha256='wrong' WHERE name=NEW.name; END"
        )
    )
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    with pytest.raises(ConfigError, match="verification failed"):
        await storage.import_legacy(settings, identities, key_file)
    counts = await database.admin_read(
        lambda db: (
            db.execute("SELECT count(*) FROM identities").fetchone()[0],
            db.execute("SELECT count(*) FROM mcp_secrets").fetchone()[0],
            db.execute("SELECT count(*) FROM mcp_settings").fetchone()[0],
        )
    )
    assert counts == (0, 0, 0)
    assert identities.is_file() and key_file.is_file()
    assert await asyncio.to_thread(
        lambda: (
            not Path(f"{identities}.migrated").exists()
            and not Path(f"{key_file}.migrated").exists()
        )
    )
    await database.close()


@pytest.mark.anyio
async def test_corrupt_imported_api_key_fails_verification_atomically(tmp_path: Path) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    await database.admin_write(
        lambda db: db.execute(
            "CREATE TRIGGER corrupt_imported_key AFTER INSERT ON mcp_secrets "
            "BEGIN UPDATE mcp_secrets SET ciphertext=x'00' WHERE key=NEW.key; END"
        )
    )
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    with pytest.raises(ConfigError):
        await storage.import_legacy(settings, identities, key_file)
    assert await database.admin_read(
        lambda db: (
            db.execute("SELECT count(*) FROM identities").fetchone()[0],
            db.execute("SELECT count(*) FROM mcp_secrets").fetchone()[0],
            db.execute("SELECT count(*) FROM mcp_settings").fetchone()[0],
        )
    ) == (0, 0, 0)
    assert identities.is_file() and key_file.is_file()
    await database.close()


@pytest.mark.anyio
async def test_import_recovers_after_sources_were_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    original_write = database.admin_write
    writes = 0

    async def fail_activation(operation):
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError("synthetic activation interruption")
        return await original_write(operation)

    monkeypatch.setattr(database, "admin_write", fail_activation)
    with pytest.raises(OSError, match="synthetic activation interruption"):
        await storage.import_legacy(settings, identities, key_file)
    monkeypatch.setattr(database, "admin_write", original_write)
    assert await asyncio.to_thread(
        lambda: Path(f"{identities}.migrated").is_file() and Path(f"{key_file}.migrated").is_file()
    )
    await storage.resume_import(identities, key_file)
    assert await asyncio.to_thread(
        lambda: (
            Path(f"{identities}.migrated").is_file()
            and not key_file.exists()
            and Path(f"{key_file}.migrated").is_file()
        )
    )
    complete = await database.admin_read(
        lambda db: db.execute(
            "SELECT value_json FROM mcp_settings WHERE key='legacy_import_complete'"
        ).fetchone()[0]
    )
    assert complete == "true"
    await database.close()


def test_envelope_binds_key_type_and_row_and_fails_without_leaking_key() -> None:
    key = base64.b64decode(MASTER_KEY)
    envelope = encrypt_secret(key, "api_key", "primary", FAKE_API_KEY)
    assert decrypt_secret(key, "api_key", "primary", envelope) == FAKE_API_KEY
    with pytest.raises(ConfigError, match="MCP_SECRET_KEY") as error:
        decrypt_secret(key, "api_key", "other-row", envelope)
    assert MASTER_KEY not in str(error.value)
    wrong_key = bytes([key[0] ^ 1, *key[1:]])
    with pytest.raises(ConfigError, match="MCP_SECRET_KEY"):
        decrypt_secret(wrong_key, "api_key", "primary", envelope)


@pytest.mark.anyio
async def test_admin_write_waits_behind_in_flight_database_operation(tmp_path: Path) -> None:
    database = Database(tmp_path / "shared.sqlite3")
    await database.start()
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    await database.reserve(
        "fake-reader",
        "fake-operation-0001",
        "create_project",
        "fake-payload-hash",
        scope,
        {
            "timestamp": "2026-12-12T00:00:00+00:00",
            "identity": "fake-reader",
            "tool": "create_project",
            "operation_id": "fake-operation-0001",
            "payload_hash": "fake-payload-hash",
            "client_id": 0,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    held = threading.Event()
    release = threading.Event()

    def hold_database_guard() -> None:
        with database._guard:
            held.set()
            release.wait(2)

    holder = asyncio.create_task(asyncio.to_thread(hold_database_guard))
    assert await asyncio.to_thread(held.wait, 1)
    admin = asyncio.create_task(
        database.admin_write(
            lambda db: db.execute(
                "INSERT INTO mcp_settings(key,value_json) VALUES('fake-panel-test','true')"
            )
        )
    )
    await asyncio.sleep(0.05)
    assert not admin.done()
    release.set()
    await holder
    await admin
    assert await database.lookup("fake-reader", "fake-operation-0001") is not None
    await database.close()


@pytest.mark.anyio
async def test_admin_reload_publishes_decrypted_per_identity_client_key(tmp_path: Path) -> None:
    from miautrix_itflow_mcp.runtime import RuntimeSnapshot

    environment, identities, key_file = _legacy_inputs(tmp_path)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    storage = AdminStorage(database, base64.b64decode(MASTER_KEY))
    await storage.import_legacy(settings, identities, key_file)
    runtime = RuntimeSnapshot(settings)
    storage.snapshot = runtime
    storage.boot_settings = settings
    storage.boot_environment = environment
    await storage.store_identity_api_key("fake-reader", "FAKE-identity-key-for-reload")

    generation = await storage.reload()
    with runtime.bind_identity("fake-reader"):
        active_client = runtime.api_for_active_identity()
    assert generation == 1
    assert active_client._key == "FAKE-identity-key-for-reload"
    await runtime.close()
    await database.close()


@pytest.mark.anyio
async def test_migration_005_upgrades_an_existing_v3_database(tmp_path: Path) -> None:
    path = tmp_path / "existing-v3.sqlite3"
    connection = sqlite3.connect(path)
    for migration in sorted(MIGRATIONS_DIR.glob("00[1-3]_*.sql")):
        for statement in migration.read_text(encoding="utf-8").split(";"):
            if statement.strip():
                connection.execute(statement)
        connection.execute(f"PRAGMA user_version={int(migration.name[:3])}")
        connection.commit()
    connection.close()

    database = Database(path)
    await database.start()
    version, tables = await database.admin_read(
        lambda db: (
            db.execute("PRAGMA user_version").fetchone()[0],
            {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            },
        )
    )
    assert version == LATEST_SCHEMA
    assert {"identities", "admin_users", "mcp_settings", "mcp_secrets", "admin_audit"} <= tables
    columns = await database.admin_read(
        lambda db: {row[1] for row in db.execute("PRAGMA table_info(admin_users)").fetchall()}
    )
    assert {"last_login_at", "last_login_source", "last_failed_at", "last_failed_source"} <= columns
    await database.close()
