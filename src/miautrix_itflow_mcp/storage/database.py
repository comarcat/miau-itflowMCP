"""SQLite persistence for idempotency, project provenance, and redacted audit."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LOG = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_warnings(raw: str | None) -> tuple[str, ...]:
    """Parse stored warnings; anything unreadable counts as none."""
    if not raw:
        return ()
    try:
        value = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


class Database:
    """Thread-serialized SQLite store; all blocking calls run via ``to_thread``."""

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self._connection: sqlite3.Connection | None = None
        self._guard = threading.RLock()
        self._lock_handle: Any = None
        self._projects: set[int] = set()
        self._reference_secret: bytes | None = None
        self._clock = clock or (lambda: datetime.now(UTC))
        self._retention_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await asyncio.to_thread(self._start)
        try:
            await asyncio.to_thread(self._retention_pass)
        except Exception:
            _LOG.error("SQLite retention pass failed.")
        self._retention_task = asyncio.create_task(self._retention_loop())

    def _start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        handle = os.fdopen(fd, "r+b", buffering=0)
        try:
            if os.name == "posix":
                os.chmod(lock_path, 0o600)
            if sys.platform == "win32":
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    handle.write(b"0")
                handle.seek(0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            handle.close()
            raise RuntimeError("The database is already in use by another instance.") from None
        except BaseException:
            handle.close()
            raise
        self._lock_handle = handle
        connection: sqlite3.Connection | None = None
        try:
            db_fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(db_fd)
            connection = sqlite3.connect(
                self.path, timeout=5, isolation_level=None, check_same_thread=False
            )
            connection.row_factory = sqlite3.Row
            with self._guard:
                version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                migration_files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql"))
                versions = [int(path.name[:3]) for path in migration_files]
                latest = max(versions, default=0)
                needed_versions = list(range(version + 1, latest + 1))
                available_versions = [target for target in versions if target > version]
                if version > latest or available_versions != needed_versions:
                    raise RuntimeError("Database schema is unsupported by this application.")
                if os.name == "posix":
                    os.chmod(self.path, 0o600)
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA secure_delete=ON")
                connection.execute("PRAGMA busy_timeout=5000")
                for source in migration_files:
                    target = int(source.name[:3])
                    if target <= version:
                        continue
                    connection.execute("BEGIN IMMEDIATE")
                    try:
                        # Naive on purpose, and limited because of it: a trigger body, a
                        # BEGIN/END block or a ';' inside a string literal would be split
                        # into fragments that do not parse (ERR-052). ``executescript``
                        # is not the way out, because it commits any pending transaction
                        # first and would undo the BEGIN IMMEDIATE above, which is what
                        # makes a migration atomic. A guard test keeps every migration
                        # inside what this can handle.
                        for statement in source.read_text(encoding="utf-8").split(";"):
                            if statement.strip():
                                connection.execute(statement)
                        connection.execute(f"PRAGMA user_version={target}")
                        connection.execute("COMMIT")
                    except BaseException:
                        connection.execute("ROLLBACK")
                        raise
                connection.execute("BEGIN IMMEDIATE")
                try:
                    connection.execute(
                        "UPDATE operations SET status='unknown', updated_at=? "
                        "WHERE status='pending' AND EXISTS (SELECT 1 FROM operation_steps "
                        "WHERE operation_steps.identity=operations.identity "
                        "AND operation_steps.operation_id=operations.operation_id "
                        "AND operation_steps.status IN ('attempting','written','unknown',"
                        "'succeeded'))",
                        (_now(),),
                    )
                    connection.execute(
                        "UPDATE operations SET status='failed',error_code='internal',"
                        "error_message=?,retryable=1,updated_at=? "
                        "WHERE status='pending' OR (status='unknown' AND NOT EXISTS "
                        "(SELECT 1 FROM operation_steps WHERE "
                        "operation_steps.identity=operations.identity AND "
                        "operation_steps.operation_id=operations.operation_id AND "
                        "operation_steps.status IN ("
                        "'attempting','written','unknown','succeeded')))",
                        (
                            "No write attempt was recorded. Retry safely with the same operation "
                            "ID.",
                            _now(),
                        ),
                    )
                    connection.execute(
                        "UPDATE operation_steps SET status='unknown' WHERE status='attempting'"
                    )
                    connection.execute(
                        "UPDATE audit SET "
                        "outcome=(SELECT status FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id), "
                        "error_code=(SELECT error_code FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id), "
                        "client_id=COALESCE(client_id,(SELECT client_id FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id)), "
                        "project_id=COALESCE(project_id,(SELECT COALESCE(project_id, "
                        "CASE WHEN entity_type='project' THEN entity_id END) FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id)), "
                        "ticket_id=COALESCE(ticket_id,(SELECT ticket_id FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id)), "
                        "entity_id=COALESCE(entity_id,(SELECT entity_id FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id)) "
                        "WHERE outcome='pending' AND EXISTS (SELECT 1 FROM operations "
                        "WHERE operations.identity=audit.identity "
                        "AND operations.operation_id=audit.operation_id "
                        "AND operations.status IN ('failed','succeeded','unknown'))"
                    )
                    connection.execute("COMMIT")
                except BaseException:
                    connection.execute("ROLLBACK")
                    raise
                self._projects = {
                    int(row[0])
                    for row in connection.execute("SELECT project_id FROM projects_created")
                }
                secret_row = connection.execute(
                    "SELECT value FROM meta WHERE key='operation_ref_secret'"
                ).fetchone()
                if secret_row is None:
                    secret = os.urandom(32)
                    connection.execute(
                        "INSERT INTO meta(key,value) VALUES('operation_ref_secret',?)", (secret,)
                    )
                else:
                    secret = bytes(secret_row[0])
                if len(secret) != 32:
                    raise RuntimeError("Database reference secret is invalid.")
                self._reference_secret = secret
            self._connection = connection
        except BaseException:
            if connection is not None:
                connection.close()
            self.close_lock()
            raise

    def close_lock(self) -> None:
        if self._lock_handle is None:
            return
        if sys.platform == "win32":
            import msvcrt

            self._lock_handle.seek(0)
            with contextlib.suppress(OSError):
                msvcrt.locking(self._lock_handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_UN)
        self._lock_handle.close()
        self._lock_handle = None

    async def close(self) -> None:
        if self._retention_task is not None:
            self._retention_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._retention_task
            self._retention_task = None
        await asyncio.to_thread(self._close)

    async def _retention_loop(self) -> None:
        while True:
            await asyncio.sleep(24 * 60 * 60)
            try:
                await asyncio.to_thread(self._retention_pass)
            except Exception:
                _LOG.error("SQLite retention pass failed.")

    async def run_retention_once(self) -> None:
        """Run bounded retention batches to completion for deterministic maintenance tests."""
        await asyncio.to_thread(self._retention_pass)

    def _timestamp(self) -> str:
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return now.astimezone(UTC).isoformat()

    def _retention_pass(self) -> None:
        for attempt in range(3):
            try:
                while self._retention_batch():
                    pass
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == 2:
                    _LOG.error("SQLite retention transaction remained busy after bounded retries.")
                    break
                # Back off without holding the connection guard so live reads can proceed.
                time.sleep(0.05 * (attempt + 1))
        for attempt in range(3):
            busy = self._checkpoint_once()
            if not busy:
                return
            if attempt < 2:
                time.sleep(0.05 * (attempt + 1))
        _LOG.error("SQLite retention checkpoint remained busy after bounded retries.")

    def _retention_batch(self) -> bool:
        with self._guard:
            db = self._db()
            now = self._clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=UTC)
            completed_before = (now.astimezone(UTC) - timedelta(days=30)).isoformat()
            audit_before = (now.astimezone(UTC) - timedelta(days=400)).isoformat()
            db.execute("PRAGMA busy_timeout=0")
            try:
                db.execute("BEGIN IMMEDIATE")
                expired = db.execute(
                    "SELECT identity,operation_id FROM operations "
                    "WHERE status IN ('succeeded','failed') AND updated_at<=? "
                    "AND (result_json IS NOT NULL OR EXISTS (SELECT 1 FROM operation_steps "
                    "WHERE operation_steps.identity=operations.identity "
                    "AND operation_steps.operation_id=operations.operation_id "
                    "AND operation_steps.result_json IS NOT NULL)) LIMIT 100",
                    (completed_before,),
                ).fetchall()
                for row in expired:
                    db.execute(
                        "UPDATE operations SET result_json=NULL "
                        "WHERE identity=? AND operation_id=?",
                        (row[0], row[1]),
                    )
                    db.execute(
                        "UPDATE operation_steps SET result_json=NULL "
                        "WHERE identity=? AND operation_id=?",
                        (row[0], row[1]),
                    )
                db.execute(
                    "DELETE FROM audit WHERE id IN (SELECT id FROM audit "
                    "WHERE timestamp<=? ORDER BY id LIMIT 100)",
                    (audit_before,),
                )
                audit_deleted = db.execute("SELECT changes()").fetchone()[0]
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                db.execute("PRAGMA busy_timeout=5000")
        return bool(expired or audit_deleted)

    def _checkpoint_once(self) -> bool:
        """Try a truncating checkpoint without waiting while holding the connection lock."""
        with self._guard:
            db = self._db()
            db.execute("PRAGMA busy_timeout=0")
            try:
                result = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                return bool(result and result[0])
            finally:
                db.execute("PRAGMA busy_timeout=5000")

    def _close(self) -> None:
        with self._guard:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            self.close_lock()

    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("Database is not started.")
        return self._connection

    async def admin_read[T](self, callback: Callable[[sqlite3.Connection], T]) -> T:
        """Run a short administration read through the runner's shared connection."""
        return await asyncio.to_thread(self._admin_read, callback)

    def _admin_read[T](self, callback: Callable[[sqlite3.Connection], T]) -> T:
        with self._guard:
            return callback(self._db())

    async def admin_write[T](self, callback: Callable[[sqlite3.Connection], T]) -> T:
        """Run one short, serialized administration transaction on the shared connection."""
        return await asyncio.to_thread(self._admin_write, callback)

    def _admin_write[T](self, callback: Callable[[sqlite3.Connection], T]) -> T:
        with self._guard:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            try:
                result = callback(db)
                db.execute("COMMIT")
                return result
            except BaseException:
                db.execute("ROLLBACK")
                raise

    async def lookup(self, identity: str, op_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._lookup, identity, op_id)

    async def reference_secret(self) -> bytes:
        return await asyncio.to_thread(self._get_reference_secret)

    def _get_reference_secret(self) -> bytes:
        with self._guard:
            if self._reference_secret is None:
                raise RuntimeError("Database reference secret is unavailable.")
            return self._reference_secret

    def _lookup(self, identity: str, op_id: str) -> dict[str, Any] | None:
        with self._guard:
            row = (
                self._db()
                .execute(
                    "SELECT * FROM operations WHERE identity=? AND operation_id=?",
                    (identity, op_id),
                )
                .fetchone()
            )
            return None if row is None else dict(row)

    async def reserve(
        self,
        identity: str,
        op_id: str,
        tool: str,
        payload_hash: str,
        scope: dict[str, int | None],
        audit: dict[str, Any],
    ) -> tuple[str, dict[str, Any] | None, int | None]:
        return await asyncio.to_thread(
            self._reserve, identity, op_id, tool, payload_hash, scope, audit
        )

    def _reserve(
        self,
        identity: str,
        op_id: str,
        tool: str,
        payload_hash: str,
        scope: dict[str, int | None],
        audit: dict[str, Any],
    ) -> tuple[str, dict[str, Any] | None, int | None]:
        with self._guard:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT * FROM operations WHERE identity=? AND operation_id=?",
                    (identity, op_id),
                ).fetchone()
                if row is None:
                    now = _now()
                    db.execute(
                        "INSERT INTO operations("
                        "identity,operation_id,tool,payload_hash,status,created_at,updated_at,"
                        "client_id,project_id,ticket_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            identity,
                            op_id,
                            tool,
                            payload_hash,
                            "pending",
                            now,
                            now,
                            scope["client_id"],
                            scope["project_id"],
                            scope["ticket_id"],
                        ),
                    )
                    audit_id = self._insert_audit(db, audit)
                    db.execute("COMMIT")
                    return "acquired", None, audit_id
                prior = dict(row)
                if prior["payload_hash"] != payload_hash:
                    db.execute("COMMIT")
                    return "mismatch", prior, None
                state = str(prior["status"])
                if (state == "failed" and bool(prior["retryable"])) or state == "unknown":
                    changed = db.execute(
                        "UPDATE operations SET status='pending',error_code=NULL,"
                        "error_message=NULL,retryable=0,updated_at=? "
                        "WHERE identity=? AND operation_id=? AND status=?",
                        (_now(), identity, op_id, state),
                    ).rowcount
                    if changed == 1:
                        audit_id = self._insert_audit(db, audit)
                        db.execute("COMMIT")
                        return "acquired", prior, audit_id
                    db.execute("COMMIT")
                    return "busy", prior, None
                if state == "pending":
                    db.execute("COMMIT")
                    return "busy", prior, None
                db.execute("COMMIT")
                return "existing", prior, None
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    async def set_status(self, identity: str, op_id: str, status: str, **fields: Any) -> None:
        await asyncio.to_thread(self._set_status, identity, op_id, status, fields)

    def _set_status(self, identity: str, op_id: str, status: str, fields: dict[str, Any]) -> None:
        allowed = {
            "result_json",
            "error_code",
            "error_message",
            "retryable",
            "entity_type",
            "entity_id",
            "verification",
            "warnings_json",
        }
        assignments = {key: value for key, value in fields.items() if key in allowed}
        if status in {"pending", "succeeded"}:
            assignments.setdefault("error_code", None)
            assignments.setdefault("error_message", None)
            assignments.setdefault("retryable", 0)
        assignments.update(status=status, updated_at=_now())
        statement = ",".join(f"{key}=?" for key in assignments)
        with self._guard:
            self._db().execute(
                f"UPDATE operations SET {statement} WHERE identity=? AND operation_id=?",  # noqa: S608
                (*assignments.values(), identity, op_id),
            )

    async def set_step(
        self,
        identity: str,
        op_id: str,
        name: str,
        status: str,
        entity_id: int | None = None,
        result: dict[str, Any] | None = None,
        project_id: int | None = None,
        verified: bool = True,
        warnings: Sequence[str] = (),
    ) -> None:
        await asyncio.to_thread(
            self._set_step,
            identity,
            op_id,
            name,
            status,
            entity_id,
            result,
            project_id,
            verified,
            tuple(warnings),
        )

    def _set_step(
        self,
        identity: str,
        op_id: str,
        name: str,
        status: str,
        entity_id: int | None,
        result: dict[str, Any] | None,
        project_id: int | None,
        verified: bool,
        warnings: tuple[str, ...],
    ) -> None:
        with self._guard:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            recorded_project = (
                project_id
                if project_id is not None and status in {"written", "succeeded"}
                else None
            )
            try:
                db.execute(
                    "INSERT INTO operation_steps("
                    "identity,operation_id,step_name,status,entity_id,result_json,"
                    "verified,warnings_json) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(identity,operation_id,step_name) "
                    "DO UPDATE SET status=excluded.status,entity_id=excluded.entity_id,"
                    "result_json=excluded.result_json,verified=excluded.verified,"
                    "warnings_json=excluded.warnings_json",
                    (
                        identity,
                        op_id,
                        name,
                        status,
                        entity_id,
                        json.dumps(result) if result is not None else None,
                        int(verified),
                        json.dumps(list(warnings)) if warnings else None,
                    ),
                )
                if recorded_project is not None:
                    db.execute(
                        "INSERT OR IGNORE INTO projects_created(project_id,created_at) VALUES(?,?)",
                        (recorded_project, _now()),
                    )
                db.execute("COMMIT")
                if recorded_project is not None:
                    self._projects.add(recorded_project)
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    async def step_status(self, identity: str, op_id: str, name: str) -> str | None:
        return await asyncio.to_thread(self._step_status, identity, op_id, name)

    async def has_attempted_step(self, identity: str, op_id: str) -> bool:
        return await asyncio.to_thread(self._has_attempted_step, identity, op_id)

    def _has_attempted_step(self, identity: str, op_id: str) -> bool:
        with self._guard:
            row = (
                self._db()
                .execute(
                    "SELECT 1 FROM operation_steps WHERE identity=? AND operation_id=? "
                    "AND status IN ('attempting','written','unknown','succeeded') LIMIT 1",
                    (identity, op_id),
                )
                .fetchone()
            )
            return row is not None

    def _step_status(self, identity: str, op_id: str, name: str) -> str | None:
        with self._guard:
            row = (
                self._db()
                .execute(
                    "SELECT status FROM operation_steps "
                    "WHERE identity=? AND operation_id=? AND step_name=?",
                    (identity, op_id, name),
                )
                .fetchone()
            )
            return None if row is None else str(row[0])

    async def step_result(self, identity: str, op_id: str, name: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._step_result, identity, op_id, name)

    def _step_result(self, identity: str, op_id: str, name: str) -> dict[str, Any] | None:
        with self._guard:
            row = (
                self._db()
                .execute(
                    "SELECT entity_id,result_json,verified,warnings_json FROM operation_steps "
                    "WHERE identity=? AND operation_id=? AND step_name=? "
                    "AND status IN ('written','succeeded')",
                    (identity, op_id, name),
                )
                .fetchone()
            )
            return None if row is None else self._step_row(row)

    @staticmethod
    def _step_row(row: sqlite3.Row, *, named: bool = False) -> dict[str, Any]:
        base = {
            "entity_id": row[0],
            "data": json.loads(row[1]) if row[1] else None,
            "verified": bool(row[2]),
            "warnings": load_warnings(row[3]),
        }
        return {**base, "step_name": row[4]} if named else base

    async def audit(self, **fields: Any) -> None:
        await asyncio.to_thread(self._audit, fields)

    @staticmethod
    def _insert_audit(db: sqlite3.Connection, fields: dict[str, Any]) -> int:
        keys = (
            "timestamp",
            "identity",
            "tool",
            "operation_id",
            "payload_hash",
            "client_id",
            "project_id",
            "ticket_id",
            "entity_id",
            "outcome",
            "error_code",
            "correlation_id",
            "duration_ms",
            "audit_key",
            # Added in migration 006. Historic rows keep NULL on purpose: they
            # genuinely predate the stable agent id, and inventing one for them
            # would be a lie the column cannot tell apart from the truth.
            "agent_id",
        )
        values = []
        for key in keys:
            if key in fields:
                values.append(fields[key])
            elif key == "timestamp":
                values.append(_now())
            elif key == "audit_key":
                values.append(os.urandom(16).hex())
            elif key == "agent_id":
                values.append(None)
            else:
                values.append(None)
        cursor = db.execute(
            f"INSERT INTO audit({','.join(keys)}) VALUES({','.join('?' for _ in keys)}) "
            "ON CONFLICT(audit_key) DO NOTHING",
            values,
        )
        if cursor.rowcount:
            return int(cursor.lastrowid or 0)
        row = db.execute(
            "SELECT id FROM audit WHERE audit_key=?", (values[keys.index("audit_key")],)
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def _audit(self, fields: dict[str, Any]) -> None:
        with self._guard:
            self._insert_audit(self._db(), fields)

    def is_created_by_mcp(self, project_id: int) -> bool:
        return project_id in self._projects

    async def last_step_result(self, identity: str, op_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._last_step_result, identity, op_id)

    def _last_step_result(self, identity: str, op_id: str) -> dict[str, Any] | None:
        with self._guard:
            row = (
                self._db()
                .execute(
                    "SELECT entity_id,result_json,verified,warnings_json,step_name "
                    "FROM operation_steps "
                    "WHERE identity=? AND operation_id=? AND status IN ('written','succeeded') "
                    "ORDER BY rowid DESC LIMIT 1",
                    (identity, op_id),
                )
                .fetchone()
            )
            return None if row is None else self._step_row(row, named=True)

    async def audit_call(self, **fields: Any) -> None:
        await self.audit(**fields)

    async def finish_audit(self, audit_id: int, **fields: Any) -> None:
        await asyncio.to_thread(self._finish_audit, audit_id, fields)

    def _finish_audit(self, audit_id: int, fields: dict[str, Any]) -> None:
        columns = {
            "outcome",
            "error_code",
            "client_id",
            "project_id",
            "ticket_id",
            "entity_id",
            "duration_ms",
        }
        values = {key: value for key, value in fields.items() if key in columns}
        assignments = ",".join(f"{key}=?" for key in values)
        with self._guard:
            self._db().execute(
                f"UPDATE audit SET {assignments} WHERE id=?",  # noqa: S608
                (*values.values(), audit_id),
            )
