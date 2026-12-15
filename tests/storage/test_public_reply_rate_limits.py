from __future__ import annotations

import asyncio
import sqlite3
import threading
from datetime import UTC, datetime, timedelta, timezone

import pytest

from miautrix_itflow_mcp.config import ConfigError
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

KEY = b"fake-public-reply-admin-key-material"


async def _storage(path):
    database = Database(path)
    await database.start()
    admin = AdminStorage(database, KEY)
    await admin.create_admin("root", "root@example.test", "fake-password-hash")
    await admin.create_identity("agent-a", "orchestrator", [1], [], None, "root", "test")
    await admin.create_identity("agent-b", "orchestrator", [1], [], None, "root", "test")
    return database, admin


def _proposal(**changes):
    proposal = {
        "enabled": False,
        "company_name": "",
        "client_ids": [],
        "ticket_cooldown_minutes": 10,
        "client_daily_limit": 20,
        "identity_permissions": {"agent-a": False, "agent-b": False},
    }
    proposal.update(changes)
    return proposal


@pytest.mark.anyio
async def test_migration_defaults_and_configuration_survive_reopen_without_history_cascade(
    tmp_path,
) -> None:
    path = tmp_path / "public-reply.sqlite"
    database, admin = await _storage(path)
    loaded = await admin.load_public_reply_configuration()
    assert loaded["public_reply_enabled"] is False
    assert loaded["public_reply_company_name"] == ""
    assert loaded["public_reply_client_ids"] == []
    assert loaded["public_reply_ticket_cooldown_minutes"] == 10
    assert loaded["public_reply_client_daily_limit"] == 20

    await admin.save_public_reply_configuration(
        _proposal(
            enabled=True,
            company_name="Example Company",
            identity_permissions={"agent-a": True, "agent-b": False},
        ),
        "root",
        "127.0.0.1",
    )
    assert await admin.public_reply_identity_permission("agent-a") is True
    assert await admin.public_reply_identity_permission("agent-b") is False
    assert await admin.public_reply_identity_permission("unknown") is False
    now = datetime.now(UTC) - timedelta(minutes=1)
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a", 1, 42, now, ticket_cooldown_minutes=10, client_daily_limit=20
        )
        is None
    )
    await database.admin_write(lambda db: db.execute("DELETE FROM identities WHERE name='agent-a'"))
    await database.close()

    reopened, reopened_admin = await _storage_reopen(path)
    loaded = await reopened_admin.load_public_reply_configuration()
    assert loaded["public_reply_enabled"] is True
    assert loaded["public_reply_company_name"] == "Example Company"
    assert loaded["identity_permissions"] == [
        {"name": "agent-b", "identity_enabled": True, "enabled": False}
    ]
    assert loaded["rate_decisions_30d"] == [{"decision": "accepted", "reason": None, "count": 1}]
    event_count = await reopened.admin_read(
        lambda db: db.execute("SELECT count(*) FROM public_reply_rate_events").fetchone()[0]
    )
    assert event_count == 1
    assert await reopened_admin.public_reply_identity_permission("agent-b") is False
    await reopened.close()


async def _storage_reopen(path):
    database = Database(path)
    await database.start()
    return database, AdminStorage(database, KEY)


@pytest.mark.anyio
async def test_rate_windows_are_utc_cross_identity_and_rejections_do_not_count(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "windows.sqlite")
    start = datetime(2026, 12, 14, 18, 45, tzinfo=timezone(timedelta(hours=-5)))
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a", 1, 42, start, ticket_cooldown_minutes=10, client_daily_limit=2
        )
        is None
    )
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            42,
            start + timedelta(minutes=9, seconds=59),
            ticket_cooldown_minutes=10,
            client_daily_limit=2,
        )
        == "ticket_cooldown"
    )
    # The cooldown boundary is open: exactly ten minutes later is eligible.
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            42,
            start + timedelta(minutes=10),
            ticket_cooldown_minutes=10,
            client_daily_limit=2,
        )
        is None
    )
    # Both accepted decisions are in the same UTC date; identities cannot evade the cap.
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            43,
            start + timedelta(minutes=11),
            ticket_cooldown_minutes=10,
            client_daily_limit=2,
        )
        == "client_daily_limit"
    )
    # The rejected attempt did not consume quota; a new UTC day begins at midnight.
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            43,
            datetime(2026, 12, 15, 0, 0, tzinfo=UTC),
            ticket_cooldown_minutes=10,
            client_daily_limit=2,
        )
        is None
    )
    rows = await database.admin_read(
        lambda db: db.execute(
            "SELECT decision,reason_code,count(*) FROM public_reply_rate_events "
            "GROUP BY decision,reason_code ORDER BY decision,reason_code"
        ).fetchall()
    )
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("accepted", None, 3),
        ("rejected", "client_daily_limit", 1),
        ("rejected", "ticket_cooldown", 1),
    ]
    earliest = await database.admin_read(
        lambda db: db.execute(
            "SELECT min(occurred_at_utc) FROM public_reply_rate_events"
        ).fetchone()[0]
    )
    assert earliest == "2026-12-14T23:45:00+00:00"
    await database.close()


@pytest.mark.anyio
async def test_parallel_rate_checks_serialize_and_only_one_ticket_decision_is_accepted(
    tmp_path,
) -> None:
    database, admin = await _storage(tmp_path / "parallel.sqlite")
    # Database.start deliberately holds a process lock for one application instance.
    # Open a second SQLite connection directly to prove BEGIN IMMEDIATE arbitrates
    # independent connections even though production startup prevents dual instances.
    second_database = Database(database.path)
    second_connection = sqlite3.connect(
        database.path, timeout=5, isolation_level=None, check_same_thread=False
    )
    second_connection.row_factory = sqlite3.Row
    second_connection.execute("PRAGMA foreign_keys=ON")
    second_connection.execute("PRAGMA busy_timeout=5000")
    second_database._connection = second_connection
    second_database._guard = threading.RLock()
    second_admin = AdminStorage(second_database, KEY)
    now = datetime(2026, 12, 14, 12, tzinfo=UTC)
    results = await asyncio.gather(
        admin.evaluate_public_reply_rate(
            "agent-a", 1, 77, now, ticket_cooldown_minutes=10, client_daily_limit=20
        ),
        second_admin.evaluate_public_reply_rate(
            "agent-b", 1, 77, now, ticket_cooldown_minutes=10, client_daily_limit=20
        ),
    )
    assert sorted(result is None for result in results) == [False, True]
    counts = await database.admin_read(
        lambda db: db.execute(
            "SELECT decision,count(*) FROM public_reply_rate_events "
            "GROUP BY decision ORDER BY decision"
        ).fetchall()
    )
    assert [(row[0], row[1]) for row in counts] == [("accepted", 1), ("rejected", 1)]
    await second_database.close()
    await database.close()


def _claim(admin, identity, operation, digest, trigger, moment):
    return admin.claim_public_reply(
        identity,
        operation,
        digest,
        1,
        99,
        trigger,
        moment,
        ticket_cooldown_minutes=10,
        client_daily_limit=20,
        company_signature="Fake Company",
    )


@pytest.mark.anyio
async def test_public_reply_claim_is_idempotent_and_rejects_payload_mismatch(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "claim-idempotency.sqlite")
    moment = datetime(2026, 12, 14, 12, tzinfo=UTC)
    digest = "a" * 64
    first = await _claim(admin, "agent-a", "reply-op-0001", digest, 700, moment)
    replay = await _claim(
        admin, "agent-a", "reply-op-0001", digest, 700, moment + timedelta(seconds=1)
    )
    mismatch = await _claim(
        admin, "agent-a", "reply-op-0001", "b" * 64, 700, moment + timedelta(seconds=2)
    )
    assert first.disposition == "claimed"
    assert replay.disposition == "existing"
    assert mismatch.disposition == "mismatch"
    counts = await database.admin_read(
        lambda db: (
            db.execute("SELECT count(*) FROM public_reply_claims").fetchone()[0],
            db.execute(
                "SELECT count(*) FROM public_reply_rate_events WHERE decision='accepted'"
            ).fetchone()[0],
        )
    )
    assert counts == (1, 1)
    assert await admin.complete_public_reply_claim("agent-a", "reply-op-0001", 701)
    completed = await database.admin_read(
        lambda db: db.execute(
            "SELECT status,reply_id FROM public_reply_claims "
            "WHERE identity_name=? AND operation_id=?",
            ("agent-a", "reply-op-0001"),
        ).fetchone()
    )
    assert tuple(completed) == ("succeeded", 701)
    await database.close()


@pytest.mark.anyio
async def test_public_reply_claim_blocks_reusing_source_across_identities(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "claim-source.sqlite")
    moment = datetime(2026, 12, 14, 12, tzinfo=UTC)
    accepted = await _claim(admin, "agent-a", "reply-op-0001", "a" * 64, 700, moment)
    assert await admin.complete_public_reply_claim("agent-a", "reply-op-0001", 701)
    duplicate = await _claim(
        admin, "agent-b", "reply-op-0002", "b" * 64, 700, moment + timedelta(minutes=11)
    )
    assert accepted.disposition == "claimed"
    assert duplicate.disposition == "rejected"
    assert duplicate.reason_code == "source_already_claimed"
    rows = await database.admin_read(
        lambda db: db.execute(
            "SELECT decision,reason_code FROM public_reply_rate_events ORDER BY id"
        ).fetchall()
    )
    assert [(row[0], row[1]) for row in rows] == [
        ("accepted", None),
        ("rejected", "source_already_claimed"),
    ]
    await database.close()


@pytest.mark.anyio
async def test_internal_ticket_client_zero_is_supported_by_rate_events_and_claims(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "client-zero.sqlite")
    moment = datetime(2026, 12, 14, 12, tzinfo=UTC)
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a",
            0,
            99,
            moment,
            ticket_cooldown_minutes=10,
            client_daily_limit=20,
        )
        is None
    )
    claim = await admin.claim_public_reply(
        "agent-a",
        "internal-ticket-reply-001",
        "c" * 64,
        0,
        100,
        0,
        moment + timedelta(minutes=1),
        ticket_cooldown_minutes=10,
        client_daily_limit=20,
        company_signature="Fake Company",
    )
    assert claim.disposition == "claimed"
    assert claim.company_signature == "Fake Company"
    assert (
        await database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM public_reply_rate_events WHERE client_id=0"
            ).fetchone()[0]
        )
        == 2
    )
    await database.close()


@pytest.mark.anyio
async def test_parallel_claims_serialize_across_independent_connections(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "claim-parallel.sqlite")
    second_database = Database(database.path)
    second_connection = sqlite3.connect(
        database.path, timeout=5, isolation_level=None, check_same_thread=False
    )
    second_connection.row_factory = sqlite3.Row
    second_connection.execute("PRAGMA foreign_keys=ON")
    second_connection.execute("PRAGMA busy_timeout=5000")
    second_database._connection = second_connection
    second_database._guard = threading.RLock()
    second_admin = AdminStorage(second_database, KEY)
    moment = datetime(2026, 12, 14, 12, tzinfo=UTC)
    claims = await asyncio.gather(
        _claim(admin, "agent-a", "reply-op-0001", "a" * 64, 700, moment),
        _claim(second_admin, "agent-b", "reply-op-0002", "b" * 64, 700, moment),
    )
    assert sorted(claim.disposition for claim in claims) == ["claimed", "rejected"]
    totals = await database.admin_read(
        lambda db: (
            db.execute("SELECT count(*) FROM public_reply_claims").fetchone()[0],
            db.execute(
                "SELECT decision,count(*) FROM public_reply_rate_events "
                "GROUP BY decision ORDER BY decision"
            ).fetchall(),
        )
    )
    assert totals[0] == 1
    assert [(row[0], row[1]) for row in totals[1]] == [("accepted", 1), ("rejected", 1)]
    await second_database.close()
    await database.close()


@pytest.mark.anyio
async def test_pending_claim_survives_restart_and_blocks_new_operation(tmp_path) -> None:
    path = tmp_path / "claim-restart.sqlite"
    database, admin = await _storage(path)
    moment = datetime(2026, 12, 14, 12, tzinfo=UTC)
    first = await _claim(admin, "agent-a", "reply-op-0001", "a" * 64, 700, moment)
    assert first.disposition == "claimed"
    await database.close()

    reopened, reopened_admin = await _storage_reopen(path)
    blocked = await _claim(
        reopened_admin,
        "agent-b",
        "reply-op-0002",
        "b" * 64,
        701,
        moment + timedelta(minutes=11),
    )
    assert blocked.disposition == "rejected"
    assert blocked.reason_code == "operation_in_progress"
    await reopened.close()


@pytest.mark.anyio
async def test_large_cooldown_minimum_dates_and_clock_rewind_fail_closed(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "extreme-windows.sqlite")
    minimum = datetime.min.replace(tzinfo=UTC)
    maximum_sqlite_integer = (1 << 63) - 1
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a",
            1,
            88,
            minimum,
            ticket_cooldown_minutes=maximum_sqlite_integer,
            client_daily_limit=20,
        )
        is None
    )
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            88,
            minimum + timedelta(microseconds=1),
            ticket_cooldown_minutes=maximum_sqlite_integer,
            client_daily_limit=20,
        )
        == "ticket_cooldown"
    )
    future = datetime.now(UTC) + timedelta(days=2)
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a", 2, 99, future, ticket_cooldown_minutes=10, client_daily_limit=20
        )
        is None
    )
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            2,
            99,
            future - timedelta(days=1),
            ticket_cooldown_minutes=10,
            client_daily_limit=20,
        )
        == "ticket_cooldown"
    )
    before = await database.admin_read(
        lambda db: db.execute("SELECT count(*) FROM public_reply_rate_events").fetchone()[0]
    )
    impossible_utc = datetime.min.replace(tzinfo=timezone(timedelta(hours=1)))
    with pytest.raises(ValueError, match="representable UTC range"):
        await admin.evaluate_public_reply_rate(
            "agent-a", 3, 100, impossible_utc, ticket_cooldown_minutes=10, client_daily_limit=20
        )
    after = await database.admin_read(
        lambda db: db.execute("SELECT count(*) FROM public_reply_rate_events").fetchone()[0]
    )
    assert after == before
    await database.close()


@pytest.mark.anyio
async def test_daily_window_excludes_future_days_and_exact_cooldown_microsecond_boundary(
    tmp_path,
) -> None:
    database, admin = await _storage(tmp_path / "window-bounds.sqlite")
    now = datetime(2026, 12, 14, 12, tzinfo=UTC)
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-a", 1, 201, now, ticket_cooldown_minutes=10, client_daily_limit=1
        )
        is None
    )
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            202,
            now + timedelta(days=1),
            ticket_cooldown_minutes=10,
            client_daily_limit=1,
        )
        is None
    )
    # The future next-day event must not consume today's quota.
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            1,
            203,
            now + timedelta(microseconds=1),
            ticket_cooldown_minutes=10,
            client_daily_limit=2,
        )
        is None
    )
    # One microsecond before the cooldown boundary is still blocked.
    assert (
        await admin.evaluate_public_reply_rate(
            "agent-b",
            2,
            201,
            now + timedelta(minutes=10, microseconds=-1),
            ticket_cooldown_minutes=10,
            client_daily_limit=20,
        )
        == "ticket_cooldown"
    )
    await database.close()


@pytest.mark.anyio
async def test_configuration_validation_is_strict_and_transactional(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "validation.sqlite")
    before = await admin.load_public_reply_configuration()
    invalid_proposals = [
        _proposal(enabled=True),
        _proposal(ticket_cooldown_minutes=True),
        _proposal(client_daily_limit=0),
        _proposal(client_ids=[-1]),
        _proposal(identity_permissions={"unknown-agent": True}),
        {**_proposal(), "unexpected": "value"},
        _proposal(company_name="Line one\nLine two"),
        _proposal(company_name="\nCompany"),
        _proposal(company_name="Company\n"),
        _proposal(company_name="\tCompany"),
    ]
    for proposal in invalid_proposals:
        with pytest.raises(ConfigError):
            await admin.save_public_reply_configuration(proposal, "root", "127.0.0.1")
    after = await admin.load_public_reply_configuration()
    assert {key: after[key] for key in before if key in after} == {
        key: before[key] for key in before if key in after
    }
    audit_count = await database.admin_read(
        lambda db: db.execute(
            "SELECT count(*) FROM admin_audit WHERE action='public_reply.settings_updated'"
        ).fetchone()[0]
    )
    assert audit_count == 0
    with pytest.raises(ValueError, match="Invalid public reply rate reason"):
        await admin.record_public_reply_rejection(
            "agent-a", 1, 1, datetime.now(UTC), reason_code="upstream text leaked"
        )
    await database.close()


@pytest.mark.anyio
async def test_audit_failure_rolls_back_settings_and_grants(tmp_path) -> None:
    database, admin = await _storage(tmp_path / "audit-rollback.sqlite")
    before = await admin.load_settings_mapping()
    await database.admin_write(
        lambda db: db.execute(
            "CREATE TRIGGER reject_public_reply_audit BEFORE INSERT ON admin_audit "
            "WHEN NEW.action='public_reply.settings_updated' "
            "BEGIN SELECT RAISE(ABORT,'test audit failure'); END"
        )
    )
    with pytest.raises(sqlite3.IntegrityError, match="test audit failure"):
        await admin.save_public_reply_configuration(
            _proposal(
                enabled=True,
                company_name="Changed Company",
                identity_permissions={"agent-a": True, "agent-b": False},
            ),
            "root",
            "127.0.0.1",
        )
    assert await admin.load_settings_mapping() == before
    assert await admin.public_reply_identity_permission("agent-a") is False
    assert (
        await database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM public_reply_identity_permissions"
            ).fetchone()[0]
        )
        == 0
    )
    await database.close()
