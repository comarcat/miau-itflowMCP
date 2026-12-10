"""Async-safe SQLite store with a process lifetime lock."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    """SQLite metadata store. Every blocking call runs in a worker thread."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._connection: sqlite3.Connection | None = None
        self._guard = threading.RLock()
        self._lock_handle: Any = None

    async def start(self) -> None:
        await asyncio.to_thread(self._start)

    def _start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        handle = open(lock_path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                if handle.read(1) == b"":
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError):
            handle.close()
            raise RuntimeError("The database is already in use by another instance.") from None
        self._lock_handle = handle
        connection = sqlite3.connect(
            self.path, timeout=30, isolation_level=None, check_same_thread=False
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        if os.name == "posix":
            os.chmod(self.path, 0o600)
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > 1:
            connection.close()
            self.close_lock()
            raise RuntimeError("Database schema is newer than this application supports.")
        if version == 0:
            migration = Path(__file__).parent / "migrations" / "001_initial.sql"
            connection.execute("BEGIN IMMEDIATE")
            try:
                for statement in migration.read_text(encoding="utf-8").split(";"):
                    if statement.strip():
                        connection.execute(statement)
                connection.execute("PRAGMA user_version=1")
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                connection.close()
                self.close_lock()
                raise
        self._connection = connection
        connection.execute(
            "UPDATE operations SET status='unknown', updated_at=? WHERE status='pending'", (_now(),)
        )

    def close_lock(self) -> None:
        if self._lock_handle is not None:
            self._lock_handle.close()
            self._lock_handle = None

    async def close(self) -> None:
        await asyncio.to_thread(self._close)

    def _close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        self.close_lock()

    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("Database is not started.")
        return self._connection

    async def reserve(
        self, identity: str, op_id: str, tool: str, payload_hash: str
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._reserve, identity, op_id, tool, payload_hash)

    def _reserve(
        self, identity: str, op_id: str, tool: str, payload_hash: str
    ) -> dict[str, Any] | None:
        with self._guard:
            db = self._db()
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM operations WHERE identity=? AND operation_id=?", (identity, op_id)
            ).fetchone()
            if row is None:
                now = _now()
                db.execute(
                    "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (identity, op_id, tool, payload_hash, "pending", now, now),
                )
                db.execute("COMMIT")
                return None
            db.execute("COMMIT")
            return dict(row)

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
        }
        assignments = {k: v for k, v in fields.items() if k in allowed}
        assignments.update(status=status, updated_at=_now())
        sql = ",".join(f"{key}=?" for key in assignments)
        with self._guard:
            self._db().execute(
                f"UPDATE operations SET {sql} WHERE identity=? AND operation_id=?",
                (*assignments.values(), identity, op_id),
            )

    async def step_status(self, identity: str, op_id: str, name: str) -> str | None:
        return await asyncio.to_thread(self._step_status, identity, op_id, name)

    def _step_status(self, identity: str, op_id: str, name: str) -> str | None:
        row = (
            self._db()
            .execute(
                "SELECT status FROM operation_steps WHERE identity=? AND operation_id=? AND step_name=?",
                (identity, op_id, name),
            )
            .fetchone()
        )
        return None if row is None else str(row[0])

    async def set_step(
        self,
        identity: str,
        op_id: str,
        name: str,
        status: str,
        entity_id: int | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        await asyncio.to_thread(self._set_step, identity, op_id, name, status, entity_id, result)

    def _set_step(
        self,
        identity: str,
        op_id: str,
        name: str,
        status: str,
        entity_id: int | None,
        result: dict[str, Any] | None,
    ) -> None:
        self._db().execute(
            "INSERT INTO operation_steps(identity,operation_id,step_name,status,entity_id,result_json) VALUES(?,?,?,?,?,?) ON CONFLICT(identity,operation_id,step_name) DO UPDATE SET status=excluded.status,entity_id=excluded.entity_id,result_json=excluded.result_json",
            (
                identity,
                op_id,
                name,
                status,
                entity_id,
                json.dumps(result) if result is not None else None,
            ),
        )

    async def audit(self, **fields: Any) -> None:
        await asyncio.to_thread(self._audit, fields)

    def _audit(self, fields: dict[str, Any]) -> None:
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
        )
        values = [fields.get(k, _now() if k == "timestamp" else None) for k in keys]
        self._db().execute(
            f"INSERT INTO audit({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", values
        )

    def is_created_by_mcp(self, project_id: int) -> bool:
        row = (
            self._db()
            .execute("SELECT 1 FROM projects_created WHERE project_id=?", (project_id,))
            .fetchone()
        )
        return row is not None

    async def record_project(self, project_id: int) -> None:
        await asyncio.to_thread(self._record_project, project_id)

    def _record_project(self, project_id: int) -> None:
        self._db().execute(
            "INSERT OR IGNORE INTO projects_created(project_id,created_at) VALUES(?,?)",
            (project_id, _now()),
        )

    async def last_step_result(self, identity: str, op_id: str):
        return await asyncio.to_thread(self._last_step_result, identity, op_id)

    def _last_step_result(self, identity: str, op_id: str):
        return (
            self._db()
            .execute(
                "SELECT entity_id,result_json FROM operation_steps WHERE identity=? AND operation_id=? AND status='succeeded' ORDER BY rowid DESC LIMIT 1",
                (identity, op_id),
            )
            .fetchone()
        )
