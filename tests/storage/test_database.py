from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest

from miautrix_itflow_mcp.storage import Database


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
async def test_refuses_newer_schema_and_releases_lock_on_start_failure(tmp_path) -> None:
    path = tmp_path / "future.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version=99")
    connection.close()
    db = Database(path)
    with pytest.raises(RuntimeError, match="newer"):
        await db.start()
    with sqlite3.connect(path) as reopened:
        reopened.execute("PRAGMA user_version=0")
    next_db = Database(path)
    await next_db.start()
    await next_db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("crash_at", ["reserved", "attempting", "written", "verified", "completed"])
async def test_crash_points_reopen_to_safe_recoverable_state(tmp_path, crash_at) -> None:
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
    expected_operation = "succeeded" if crash_at == "completed" else "unknown"
    assert (await resumed.lookup("crash", "crash-op-001"))["status"] == expected_operation
    audit_outcome = await asyncio.to_thread(
        lambda: resumed._connection.execute(
            "SELECT outcome FROM audit WHERE operation_id='crash-op-001'"
        ).fetchone()[0]
    )
    assert audit_outcome == ("succeeded" if crash_at == "completed" else "unknown")
    if crash_at in {"written", "verified", "completed"}:
        expected_step = "written" if crash_at == "written" else "succeeded"
        assert await resumed.step_status("crash", "crash-op-001", "create") == expected_step
        assert resumed.is_created_by_mcp(901)
        result = await resumed.step_result("crash", "crash-op-001", "create")
        assert result == {"entity_id": 901, "data": {"project_id": 901}}
    elif crash_at in {"reserved", "attempting"}:
        step = await resumed.step_status("crash", "crash-op-001", "create")
        assert step == (None if crash_at == "reserved" else "unknown")
    await resumed.close()
