from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

import miautrix_itflow_mcp.storage.database as database_module
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage


def _audit() -> dict[str, object]:
    return {
        "identity": "fake-reader",
        "tool": "create_project",
        "operation_id": "op-crash-001",
        "payload_hash": "a" * 64,
        "outcome": "pending",
        "duration_ms": 0,
    }


@pytest.mark.anyio
async def test_migrations_lock_permissions_and_reopen_unknown(tmp_path) -> None:
    path = tmp_path / "state.sqlite"
    db = Database(path)
    await db.start()
    pragmas = await asyncio.to_thread(
        lambda: (
            db._connection.execute("PRAGMA journal_mode").fetchone()[0],
            db._connection.execute("PRAGMA foreign_keys").fetchone()[0],
            db._connection.execute("PRAGMA busy_timeout").fetchone()[0],
        )
    )

    assert str(pragmas[0]).lower() == "wal"
    assert pragmas[1] == 1
    assert pragmas[2] == 5000
    operations_columns = await asyncio.to_thread(
        lambda: {
            row[1]: row[3]
            for row in db._connection.execute("PRAGMA table_info(operations)").fetchall()
        }
    )
    assert operations_columns["client_id"] == 1
    assert operations_columns["global_scope"] == 1
    with pytest.raises(sqlite3.IntegrityError):
        await asyncio.to_thread(
            db._connection.execute,
            "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,"
            "created_at,updated_at,client_id) VALUES('x','y','z','h','pending','n','n',NULL)",
        )
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    acquired, _, _ = await db.reserve(
        "fake-reader", "op-crash-001", "create_project", "a" * 64, scope, _audit()
    )
    assert acquired == "acquired"
    await db.set_step("fake-reader", "op-crash-001", "project", "attempting")
    second = Database(path)
    with pytest.raises(RuntimeError, match="already in use"):
        await second.start()
    await db.close()

    reopened = Database(path)
    await reopened.start()
    assert (await reopened.lookup("fake-reader", "op-crash-001"))["status"] == "unknown"
    assert await reopened.step_status("fake-reader", "op-crash-001", "project") == "unknown"
    await reopened.close()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.with_suffix(".sqlite.lock").stat().st_mode & 0o777 == 0o600


@pytest.mark.anyio
async def test_unknown_reclaim_is_compare_and_set(tmp_path) -> None:
    db = Database(tmp_path / "cas.sqlite")
    await db.start()
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    await db.reserve("i", "op-cas-001", "x", "h", scope, _audit())
    await db.set_status("i", "op-cas-001", "unknown")
    results = await asyncio.gather(
        *[db.reserve("i", "op-cas-001", "x", "h", scope, _audit()) for _ in range(12)]
    )
    assert sum(result[0] == "acquired" for result in results) == 1
    assert sum(result[0] == "busy" for result in results) == 11
    await db.close()


@pytest.mark.anyio
async def test_startup_marks_reserved_without_attempt_as_retryable(tmp_path) -> None:
    path = tmp_path / "reserved-before-attempt.sqlite"
    db = Database(path)
    await db.start()
    await db.reserve(
        "fake-reader",
        "op-no-attempt",
        "create_project",
        "a" * 64,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        _audit(),
    )
    await db.close()

    reopened = Database(path)
    await reopened.start()
    recovered = await reopened.lookup("fake-reader", "op-no-attempt")
    assert recovered is not None
    assert recovered["status"] == "failed"
    assert recovered["retryable"] == 1
    assert "same operation ID" in recovered["error_message"]
    assert await reopened.step_status("fake-reader", "op-no-attempt", "project") is None
    await reopened.close()


@pytest.mark.anyio
async def test_refuses_newer_schema_and_releases_lock_on_start_failure(tmp_path) -> None:
    path = tmp_path / "future.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version=99")
    connection.close()
    if os.name == "posix":
        os.chmod(path, 0o644)
        original_mode = path.stat().st_mode & 0o777
    db = Database(path)
    with pytest.raises(RuntimeError, match="unsupported"):
        await db.start()
    with sqlite3.connect(path) as reopened:
        assert reopened.execute("PRAGMA user_version").fetchone()[0] == 99
        assert reopened.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == original_mode
    assert not await asyncio.to_thread(Path(str(path) + "-wal").exists)
    with sqlite3.connect(path) as reset:
        reset.execute("PRAGMA user_version=0")
    next_db = Database(path)
    await next_db.start()
    await next_db.close()


@pytest.mark.anyio
async def test_synthetic_second_migration_is_atomic_and_retryable(tmp_path, monkeypatch) -> None:
    migration_dir = tmp_path / "migrations"
    migration_dir.mkdir()
    source = Path(database_module.__file__).parent / "migrations" / "001_initial.sql"
    (migration_dir / "001_initial.sql").write_text(
        source.read_text(encoding="utf-8"), encoding="utf-8"
    )
    meta = Path(database_module.__file__).parent / "migrations" / "002_meta.sql"
    (migration_dir / "002_meta.sql").write_text(meta.read_text(encoding="utf-8"), encoding="utf-8")
    second = migration_dir / "003_synthetic.sql"
    second.write_text(
        "CREATE TABLE synthetic_migration (value INTEGER NOT NULL);"
        "INSERT INTO table_that_does_not_exist VALUES (1);",
        encoding="utf-8",
    )
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", migration_dir)
    original_connect = sqlite3.connect
    rollbacks = 0

    class RecordingConnection:
        def __init__(self, connection):
            object.__setattr__(self, "_connection", connection)

        def __getattr__(self, name):
            return getattr(self._connection, name)

        def __setattr__(self, name, value):
            setattr(self._connection, name, value)

        def execute(self, statement, *args):
            nonlocal rollbacks
            if statement.strip().upper() == "ROLLBACK":
                rollbacks += 1
            return self._connection.execute(statement, *args)

    def recording_connect(*args, **kwargs):
        return RecordingConnection(original_connect(*args, **kwargs))

    monkeypatch.setattr(sqlite3, "connect", recording_connect)
    path = tmp_path / "migration.sqlite"
    failed = Database(path)
    with pytest.raises(sqlite3.OperationalError):
        await failed.start()
    assert rollbacks == 1
    monkeypatch.setattr(sqlite3, "connect", original_connect)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name='synthetic_migration'"
            ).fetchone()
            is None
        )

    second.write_text(
        "CREATE TABLE synthetic_migration (value INTEGER NOT NULL);", encoding="utf-8"
    )
    recovered = Database(path)
    await recovered.start()
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name='synthetic_migration'"
            ).fetchone()[0]
            == "synthetic_migration"
        )
    await recovered.close()


@pytest.mark.anyio
async def test_refuses_schema_with_a_missing_migration_path_without_touching_it(
    tmp_path, monkeypatch
) -> None:
    migration_dir = tmp_path / "gapped-migrations"
    migration_dir.mkdir()
    (migration_dir / "001_initial.sql").write_text(
        "CREATE TABLE first (id INTEGER);", encoding="utf-8"
    )
    (migration_dir / "003_last.sql").write_text("CREATE TABLE last (id INTEGER);", encoding="utf-8")
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", migration_dir)
    path = tmp_path / "gapped.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=1")
    db = Database(path)
    with pytest.raises(RuntimeError, match="unsupported"):
        await db.start()
    with sqlite3.connect(path) as reopened:
        assert reopened.execute("PRAGMA user_version").fetchone()[0] == 1
        assert reopened.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        tables = reopened.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert tables == []


@pytest.mark.anyio
@pytest.mark.parametrize("crash_at", ["reserved", "attempting", "written", "verified", "completed"])
async def test_A15_crash_points_reopen_to_safe_recoverable_state(tmp_path, crash_at) -> None:
    path = tmp_path / f"{crash_at}.sqlite"
    db = Database(path)
    await db.start()
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    crash_audit = _audit()
    crash_audit.update(identity="crash", operation_id="crash-op-001")
    await db.reserve("crash", "crash-op-001", "create_project", "hash", scope, crash_audit)
    if crash_at != "reserved":
        await db.set_step("crash", "crash-op-001", "create", "attempting")
    if crash_at in {"written", "verified", "completed"}:
        await db.set_step(
            "crash",
            "crash-op-001",
            "create",
            "written",
            901,
            {"project_id": 901},
            project_id=901,
        )
    if crash_at in {"verified", "completed"}:
        await db.set_step("crash", "crash-op-001", "create", "succeeded", 901, {"project_id": 901})
    if crash_at == "completed":
        await db.set_status(
            "crash",
            "crash-op-001",
            "succeeded",
            result_json='{"project_id":901}',
            entity_type="project",
            entity_id=901,
            verification="verified",
        )
    await db.close()

    resumed = Database(path)
    await resumed.start()
    expected_operation = {
        "reserved": "failed",
        "completed": "succeeded",
    }.get(crash_at, "unknown")
    operation = await resumed.lookup("crash", "crash-op-001")
    assert operation["status"] == expected_operation
    if crash_at == "reserved":
        assert operation["error_code"] == "internal"
        assert operation["retryable"] == 1
    audit_outcome = await asyncio.to_thread(
        lambda: resumed._connection.execute(
            "SELECT outcome FROM audit WHERE operation_id='crash-op-001'"
        ).fetchone()[0]
    )
    assert audit_outcome == expected_operation
    if crash_at in {"written", "verified", "completed"}:
        expected_step = "written" if crash_at == "written" else "succeeded"
        assert await resumed.step_status("crash", "crash-op-001", "create") == expected_step
        assert resumed.is_created_by_mcp(901)
        result = await resumed.step_result("crash", "crash-op-001", "create")
        assert result == {
            "entity_id": 901,
            "data": {"project_id": 901},
            "verified": True,
            "warnings": (),
        }
    elif crash_at in {"reserved", "attempting"}:
        step = await resumed.step_status("crash", "crash-op-001", "create")
        assert step == (None if crash_at == "reserved" else "unknown")
    await resumed.close()


@pytest.mark.anyio
async def test_step_warnings_and_verified_flag_survive_reopen(tmp_path) -> None:
    path = tmp_path / "warn.sqlite"
    db = Database(path)
    await db.start()
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    await db.reserve("w", "warn-op-0001", "create_project", "hash", scope, _audit())
    await db.set_step(
        "w",
        "warn-op-0001",
        "one",
        "succeeded",
        7,
        {"id": 7},
        verified=False,
        warnings=("assigned_to: ITFlow stored a different value.", "second"),
    )
    await db.set_step("w", "warn-op-0001", "two", "succeeded", 8, {"id": 8})
    await db.set_status("w", "warn-op-0001", "succeeded", warnings_json='["x"]')
    await db.close()

    reopened = Database(path)
    await reopened.start()
    first = await reopened.step_result("w", "warn-op-0001", "one")
    assert first == {
        "entity_id": 7,
        "data": {"id": 7},
        "verified": False,
        "warnings": ("assigned_to: ITFlow stored a different value.", "second"),
    }
    second = await reopened.step_result("w", "warn-op-0001", "two")
    assert second is not None and second["verified"] is True and second["warnings"] == ()
    last = await reopened.last_step_result("w", "warn-op-0001")
    assert last is not None and last["entity_id"] == 8
    assert (await reopened.lookup("w", "warn-op-0001"))["warnings_json"] == '["x"]'
    await reopened.close()


def test_load_warnings_tolerates_garbage() -> None:
    load = database_module.load_warnings
    assert load(None) == () and load("") == () and load("not json") == ()
    assert load('{"a": 1}') == () and load('["a", 3, "b"]') == ("a", "b")


@pytest.mark.anyio
async def test_retention_scrubs_completed_results_but_preserves_unknown(tmp_path) -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    db = Database(tmp_path / "retention.sqlite", clock=lambda: now)
    await db.start()
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    for op_id, state in (("expired", "succeeded"), ("unresolved", "unknown")):
        fields = _audit()
        fields.update(identity="retention", operation_id=op_id)
        await db.reserve("retention", op_id, "create_project", op_id, scope, fields)
        await db.set_step("retention", op_id, "create", "succeeded", 90, {"secret": op_id})
        await db.set_status(
            "retention",
            op_id,
            state,
            result_json=(
                '{"secret":"retention-marker-unique"}'
                if op_id == "expired"
                else '{"secret":"kept-unresolved"}'
            ),
            entity_type="project",
            entity_id=90,
            verification="verified",
            warnings_json='["fixed warning"]',
        )
    await asyncio.to_thread(
        db._connection.execute,
        "UPDATE operations SET updated_at='2026-10-01T00:00:00+00:00'",
    )
    await asyncio.to_thread(
        db._connection.execute,
        "UPDATE audit SET timestamp='2025-01-01T00:00:00+00:00'",
    )
    await db.close()
    db = Database(db.path, clock=lambda: now)
    await db.start()
    assert db._retention_task is not None
    completed = await db.lookup("retention", "expired")
    unresolved = await db.lookup("retention", "unresolved")
    assert completed is not None and completed["result_json"] is None
    assert completed["entity_id"] == 90 and completed["warnings_json"] == '["fixed warning"]'
    assert unresolved is not None and unresolved["result_json"] is not None
    expired_step = await db.step_result("retention", "expired", "create")
    assert expired_step is not None and expired_step["entity_id"] == 90
    assert expired_step["data"] is None
    assert await db.step_result("retention", "unresolved", "create") is not None
    audit_count = await asyncio.to_thread(
        lambda: db._connection.execute("SELECT count(*) FROM audit").fetchone()[0]
    )
    assert audit_count == 0
    wal = Path(str(db.path) + "-wal")
    file_bytes = await asyncio.to_thread(db.path.read_bytes)
    wal_exists = await asyncio.to_thread(wal.exists)
    wal_bytes = await asyncio.to_thread(wal.read_bytes) if wal_exists else b""
    assert b"retention-marker-unique" not in file_bytes
    assert b"retention-marker-unique" not in wal_bytes
    await db.close()


@pytest.mark.anyio
async def test_retention_catches_up_across_many_batches(tmp_path) -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    path = tmp_path / "retention-backlog.sqlite"
    db = Database(path, clock=lambda: now)
    await db.start()
    stale = "2026-01-01T00:00:00+00:00"
    await asyncio.to_thread(
        lambda: db._connection.executemany(
            "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,result_json,"
            "created_at,updated_at,client_id) VALUES(?,?,?,?,?,?,?,?,?)",
            [
                ("many", f"old-{index}", "create_project", "h", "succeeded", "{}", stale, stale, 0)
                for index in range(235)
            ],
        )
    )
    await db.run_retention_once()
    remaining = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT count(*) FROM operations WHERE result_json IS NOT NULL AND updated_at<=?",
            ("2026-11-10T00:00:00+00:00",),
        ).fetchone()[0]
    )
    assert remaining == 0
    await db.close()


@pytest.mark.anyio
async def test_retention_checkpoint_is_bounded_when_reader_pins_wal(tmp_path, caplog) -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    path = tmp_path / "retention-pinned.sqlite"
    db = Database(path, clock=lambda: now)
    await db.start()
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("PRAGMA journal_mode=WAL")
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM operations").fetchone()
    stale = "2026-01-01T00:00:00+00:00"
    await asyncio.to_thread(
        db._connection.execute,
        "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,result_json,"
        "created_at,updated_at,client_id) VALUES('pin','expired','create_project','h',"
        "'succeeded','{}',?, ?,0)",
        (stale, stale),
    )
    started = time.monotonic()
    await db.run_retention_once()
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    assert "checkpoint remained busy after bounded retries" in caplog.text
    reader.execute("ROLLBACK")
    reader.close()
    await db.close()


@pytest.mark.anyio
async def test_retention_transaction_does_not_block_live_lookup_under_external_writer(
    tmp_path, monkeypatch
):
    path = tmp_path / "retention-writer.sqlite"
    db = Database(path)
    await db.start()
    external = sqlite3.connect(path, isolation_level=None)
    external.execute("PRAGMA journal_mode=WAL")
    external.execute("BEGIN IMMEDIATE")
    original_guard = db._guard
    guard_acquired = threading.Event()

    class ObservedGuard:
        def __enter__(self):
            original_guard.acquire()
            guard_acquired.set()
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            original_guard.release()

    monkeypatch.setattr(db, "_guard", ObservedGuard())
    retention = asyncio.create_task(db.run_retention_once())
    assert await asyncio.to_thread(guard_acquired.wait, 1)
    started = time.monotonic()
    lookup = asyncio.create_task(db.lookup("missing", "operation"))
    try:
        assert await asyncio.wait_for(asyncio.shield(lookup), timeout=0.5) is None
    except TimeoutError:
        lookup_elapsed = time.monotonic() - started
    else:
        lookup_elapsed = time.monotonic() - started
    finally:
        external.execute("ROLLBACK")
        external.close()
    await asyncio.wait_for(retention, timeout=1)
    if not lookup.done():
        await lookup
    assert lookup_elapsed < 0.5
    await db.close()


@pytest.mark.anyio
async def test_checkpoint_retry_wait_does_not_hold_database_guard(tmp_path, monkeypatch) -> None:
    db = Database(tmp_path / "retention-guard.sqlite")
    await db.start()
    calls = 0

    def busy_once() -> bool:
        nonlocal calls
        calls += 1
        return calls == 1

    def assert_guard_available(_delay: float) -> None:
        acquired = threading.Event()

        def lock_probe() -> None:
            with db._guard:
                acquired.set()

        thread = threading.Thread(target=lock_probe)
        thread.start()
        thread.join(timeout=0.5)
        assert acquired.is_set()

    monkeypatch.setattr(db, "_checkpoint_once", busy_once)
    monkeypatch.setattr(database_module.time, "sleep", assert_guard_available)
    await db.run_retention_once()
    assert calls == 2
    await db.close()


@pytest.mark.anyio
async def test_retention_loop_survives_a_failed_daily_pass(tmp_path, monkeypatch, caplog) -> None:
    db = Database(tmp_path / "retention-retry.sqlite")
    await db.start()
    called = threading.Event()
    logged = threading.Event()
    sleep_calls = 0
    blocker = asyncio.Event()

    class RetentionLogHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "SQLite retention pass failed" in record.getMessage():
                logged.set()

    logger = logging.getLogger("miautrix_itflow_mcp.storage.database")
    handler = RetentionLogHandler()
    logger.addHandler(handler)

    def flaky_pass() -> None:
        called.set()
        raise sqlite3.OperationalError("locked")

    async def immediate_once(seconds: float) -> None:
        nonlocal sleep_calls
        assert seconds == 24 * 60 * 60
        sleep_calls += 1
        if sleep_calls > 1:
            await blocker.wait()

    monkeypatch.setattr(db, "_retention_pass", flaky_pass)
    monkeypatch.setattr(database_module.asyncio, "sleep", immediate_once)
    task = asyncio.create_task(db._retention_loop())
    try:
        assert await asyncio.to_thread(called.wait, 1)
        assert await asyncio.to_thread(logged.wait, 1)
        assert not task.done()
        assert "SQLite retention pass failed" in caplog.text
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        logger.removeHandler(handler)
        await db.close()


@pytest.mark.anyio
async def test_reference_secret_persists_across_database_reopen(tmp_path) -> None:
    path = tmp_path / "secret.sqlite"
    first = Database(path)
    await first.start()
    secret = await first.reference_secret()
    assert len(secret) == 32
    await first.close()
    reopened = Database(path)
    await reopened.start()
    assert await reopened.reference_secret() == secret
    await reopened.close()


def test_every_migration_survives_the_naive_semicolon_split() -> None:
    """The runner splits migration SQL on ``;`` and executes each fragment, which a
    trigger body, a ``BEGIN``/``END`` block or a semicolon inside a string literal
    silently breaks (ERR-052). ``executescript`` is not the escape hatch: it commits
    any pending transaction first, which would undo the runner's explicit
    ``BEGIN IMMEDIATE`` and with it the atomicity of a migration. So the constraint is
    real, and this test is where someone writing the next migration learns it instead
    of reading a wall of unrelated failures.
    """
    offenders: list[str] = []
    for path in sorted(database_module.MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")):
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        if "create trigger" in lowered or "begin" in lowered:
            offenders.append(f"{path.name}: a trigger or BEGIN/END block cannot be split on ';'")
        # A ';' inside a quoted literal is indistinguishable from a statement end.
        in_literal = False
        for character in text:
            if character == "'":
                in_literal = not in_literal
            elif character == ";" and in_literal:
                offenders.append(f"{path.name}: a ';' inside a string literal")
                break
        if in_literal:
            offenders.append(f"{path.name}: an unterminated string literal")
    assert offenders == [], (
        "These migrations need the runner to parse SQL properly before they can ship: "
        + "; ".join(offenders)
    )


@pytest.mark.anyio
async def test_upgrade_from_schema_nine_installs_public_reply_defaults(
    tmp_path, monkeypatch
) -> None:
    source_dir = database_module.MIGRATIONS_DIR
    prior_migrations = tmp_path / "prior-migrations"
    prior_migrations.mkdir()
    for migration in source_dir.glob("[0-9][0-9][0-9]_*.sql"):
        if int(migration.name[:3]) <= 9:
            shutil.copyfile(migration, prior_migrations / migration.name)
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", prior_migrations)
    path = tmp_path / "schema-nine.sqlite"
    old = Database(path)
    await old.start()
    assert await old.admin_read(lambda db: db.execute("PRAGMA user_version").fetchone()[0]) == 9
    await old.close()

    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", source_dir)
    upgraded = Database(path)
    await upgraded.start()
    result = await upgraded.admin_read(
        lambda db: (
            int(db.execute("PRAGMA user_version").fetchone()[0]),
            {
                str(row[0]): str(row[1])
                for row in db.execute(
                    "SELECT key,value_json FROM mcp_settings WHERE key LIKE 'public_reply_%'"
                )
            },
            {
                str(row[0])
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            },
        )
    )
    assert result[0] == 11
    assert result[1] == {}
    assert "public_reply_identity_permissions" in result[2]
    assert "public_reply_rate_events" in result[2]
    assert "public_reply_claims" in result[2]
    defaults = await AdminStorage(
        upgraded, b"fake-migration-test-secret-key"
    ).load_public_reply_configuration()
    assert defaults["public_reply_enabled"] is False
    assert defaults["public_reply_company_name"] == ""
    assert defaults["public_reply_ticket_cooldown_minutes"] == 10
    assert defaults["public_reply_client_daily_limit"] == 20
    await upgraded.close()


async def _schema_ten_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Database, Path]:
    source_dir = database_module.MIGRATIONS_DIR
    prior_migrations = tmp_path / "schema-ten-migrations"
    prior_migrations.mkdir()
    for migration in source_dir.glob("[0-9][0-9][0-9]_*.sql"):
        if int(migration.name[:3]) <= 10:
            shutil.copyfile(migration, prior_migrations / migration.name)
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", prior_migrations)
    path = tmp_path / "schema-ten.sqlite"
    old = Database(path)
    await old.start()
    assert await old.admin_read(lambda db: db.execute("PRAGMA user_version").fetchone()[0]) == 10
    await old.admin_write(
        lambda db: (
            db.execute(
                "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,"
                "created_at,updated_at,client_id) VALUES(?,?,?,?,?,?,?,?)",
                (
                    "legacy",
                    "legacy-operation-001",
                    "create_project",
                    "a" * 64,
                    "succeeded",
                    "2026-12-01T00:00:00+00:00",
                    "2026-12-01T00:00:00+00:00",
                    0,
                ),
            ),
            db.execute(
                "INSERT INTO public_reply_rate_events(id,identity_name,client_id,ticket_id,"
                "occurred_at_utc,decision,reason_code) VALUES(?,?,?,?,?,?,?)",
                (
                    41,
                    "legacy",
                    7,
                    9,
                    "2026-12-01T00:00:00+00:00",
                    "rejected",
                    "global_disabled",
                ),
            ),
        )
    )
    await old.close()
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", source_dir)
    return Database(path), path


@pytest.mark.anyio
async def test_upgrade_from_schema_ten_preserves_rows_and_defaults_legacy_scope_false(
    tmp_path, monkeypatch
) -> None:
    upgraded, _ = await _schema_ten_database(tmp_path, monkeypatch)
    await upgraded.start()
    result = await upgraded.admin_read(
        lambda db: (
            int(db.execute("PRAGMA user_version").fetchone()[0]),
            db.execute(
                "SELECT client_id,project_id,ticket_id,global_scope FROM operations "
                "WHERE identity='legacy' AND operation_id='legacy-operation-001'"
            ).fetchone(),
            db.execute(
                "SELECT id,identity_name,client_id,ticket_id,decision,reason_code,operation_id "
                "FROM public_reply_rate_events WHERE id=41"
            ).fetchone(),
        )
    )
    assert result[0] == 11
    assert tuple(result[1]) == (0, None, None, 0)
    assert tuple(result[2]) == (41, "legacy", 7, 9, "rejected", "global_disabled", None)
    await upgraded.close()


@pytest.mark.anyio
async def test_schema_eleven_migration_failure_rolls_back_all_ddl_and_data_changes(
    tmp_path, monkeypatch
) -> None:
    upgraded, path = await _schema_ten_database(tmp_path, monkeypatch)
    source_dir = database_module.MIGRATIONS_DIR
    migration_dir = tmp_path / "failing-migrations"
    migration_dir.mkdir()
    for migration in source_dir.glob("[0-9][0-9][0-9]_*.sql"):
        shutil.copyfile(migration, migration_dir / migration.name)
    migration = migration_dir / "011_public_reply_claims.sql"
    migration.write_text(
        migration.read_text(encoding="utf-8")
        + "\nSELECT nonexistent_column FROM nonexistent_table;\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(database_module, "MIGRATIONS_DIR", migration_dir)
    with pytest.raises(sqlite3.OperationalError):
        await upgraded.start()

    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
        columns = {row[1] for row in connection.execute("PRAGMA table_info(operations)")}
        assert "global_scope" not in columns
        event_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(public_reply_rate_events)")
        }
        assert "operation_id" not in event_columns
        assert connection.execute(
            "SELECT id,reason_code FROM public_reply_rate_events WHERE id=41"
        ).fetchone() == (41, "global_disabled")
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='public_reply_claims'"
            ).fetchone()
            is None
        )
    finally:
        connection.close()
