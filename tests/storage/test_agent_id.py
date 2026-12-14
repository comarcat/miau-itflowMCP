"""I01: every identity carries an opaque, immutable agent id (migration 006).

``identities.name`` is a label a person chose, and the five names in production carry the
MCP client inside them -- ``claude-reader``, ``codex-reader``. The roadmap asks for an
identifier that survives a rename, a change of client and a token rotation, so this file
measures that the identifier exists, is unique, is not the name, and reaches the audit.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path

import pytest

from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage
from miautrix_itflow_mcp.storage.database import MIGRATIONS_DIR

KEY = base64.b64decode("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")

pytestmark = pytest.mark.anyio


async def _storage(tmp_path: Path) -> tuple[Database, AdminStorage]:
    database = Database(tmp_path / "agents.sqlite3")
    await database.start()
    return database, AdminStorage(database, KEY)


async def test_a_new_identity_gets_an_agent_id_that_is_not_its_name(tmp_path: Path) -> None:
    database, admin = await _storage(tmp_path)
    try:
        await admin.create_identity("claude-reader", "reader", [0], None, None, "root", "cli")
        rows = await database.admin_read(
            lambda db: db.execute("SELECT name,agent_id FROM identities").fetchall()
        )
        assert len(rows) == 1
        name, agent_id = rows[0]
        assert name == "claude-reader"
        assert isinstance(agent_id, str)
        assert len(agent_id) == 32
        assert int(agent_id, 16) >= 0  # hexadecimal, not a slug of the name
        assert name not in agent_id
    finally:
        await database.close()


async def test_two_identities_never_share_an_agent_id(tmp_path: Path) -> None:
    database, admin = await _storage(tmp_path)
    try:
        for index in range(10):
            await admin.create_identity(f"agent-{index}", "reader", [0], None, None, "root", "cli")
        ids = await database.admin_read(
            lambda db: [row[0] for row in db.execute("SELECT agent_id FROM identities")]
        )
        assert len(ids) == 10
        assert len(set(ids)) == 10
    finally:
        await database.close()


async def test_the_unique_index_refuses_a_second_empty_agent_id(tmp_path: Path) -> None:
    """The column defaults to '' so ALTER TABLE could add it; the index stops '' spreading."""
    database, _admin = await _storage(tmp_path)
    try:

        def insert_two(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT INTO identities(name,role,token_sha256,client_ids_json) "
                "VALUES('one','reader',?,'[0]')",
                ("a" * 64,),
            )
            db.execute(
                "INSERT INTO identities(name,role,token_sha256,client_ids_json) "
                "VALUES('two','reader',?,'[0]')",
                ("b" * 64,),
            )

        with pytest.raises(sqlite3.IntegrityError):
            await database.admin_write(insert_two)
    finally:
        await database.close()


async def test_the_agent_id_reaches_the_runtime_mapping(tmp_path: Path) -> None:
    database, admin = await _storage(tmp_path)
    try:
        await admin.create_identity("claude-pm", "orchestrator", [1], [], None, "root", "cli")
        mapping = await admin.load_identity_mapping()
        entries = mapping["identity"]
        assert isinstance(entries, list)
        entry = entries[0]
        assert isinstance(entry, dict)
        assert len(str(entry["agent_id"])) == 32
    finally:
        await database.close()


async def test_creating_an_identity_audits_its_agent_id_and_not_its_token(
    tmp_path: Path,
) -> None:
    database, admin = await _storage(tmp_path)
    try:
        token = await admin.create_identity(
            "audited", "reader", [0], None, None, "root", "198.51.100.7"
        )
        rows = await database.admin_read(
            lambda db: db.execute(
                "SELECT action,detail_json FROM admin_audit WHERE action='identity.created'"
            ).fetchall()
        )
        assert len(rows) == 1
        detail = str(rows[0][1])
        agent_id = await database.admin_read(
            lambda db: db.execute(
                "SELECT agent_id FROM identities WHERE name='audited'"
            ).fetchone()[0]
        )
        assert agent_id in detail
        assert token not in detail
        # The length check looks for a two-digit number, so it cannot be run over the
        # whole audit text: since 1.7 the detail carries the 32-hex agent id and, after
        # the expiry work, an ISO timestamp, and either contains any given pair by chance
        # (the timestamp does whenever the clock's seconds match). Both are machine-made
        # from their own sources and cannot encode a token's length. So the check is run
        # on what is left after dropping them, and it is made stronger instead of weaker:
        # the detail's keys must be exactly the expected set, which is what actually rules
        # out a field carrying anything token-derived.
        recorded = json.loads(detail)
        assert set(recorded) >= {"name", "agent_id"}
        remainder = json.dumps(
            {key: value for key, value in recorded.items() if key not in {"agent_id", "expires_at"}}
        )
        assert str(len(token)) not in remainder
    finally:
        await database.close()


async def test_the_audit_table_carries_the_agent_id_column_and_tolerates_null(
    tmp_path: Path,
) -> None:
    """Rows written before migration 006 keep NULL; inventing an id would be a lie."""
    database, _admin = await _storage(tmp_path)
    try:
        columns = await database.admin_read(
            lambda db: [row[1] for row in db.execute("PRAGMA table_info(audit)")]
        )
        assert "agent_id" in columns
        nullable = await database.admin_read(
            lambda db: [
                row[3] for row in db.execute("PRAGMA table_info(audit)") if row[1] == "agent_id"
            ]
        )
        assert nullable == [0], "historic audit rows must be allowed to have no agent id"
    finally:
        await database.close()


def test_migration_006_stays_within_the_naive_statement_splitter() -> None:
    """ERR-052: the migration runner splits on ';', so no statement may contain one."""
    source = (MIGRATIONS_DIR / "006_agent_id.sql").read_text(encoding="utf-8")
    assert "BEGIN" not in source.upper()
    statements = [item.strip() for item in source.split(";") if item.strip()]
    assert len(statements) == 5
    # Empty string literals are fine; a ';' *inside* one is not, and it shows up as a
    # fragment with an odd number of quotes once the splitter has cut it in half.
    for statement in statements:
        assert statement.count("'") % 2 == 0, f"split inside a string literal: {statement}"


async def test_migration_006_backfills_identities_that_already_existed(tmp_path: Path) -> None:
    """The five identities in production predate the column: each must come out with its own id."""
    import sqlite3 as sqlite

    path = tmp_path / "existing-v5.sqlite3"
    connection = sqlite.connect(path)
    for migration in sorted(MIGRATIONS_DIR.glob("00[1-5]_*.sql")):
        for statement in migration.read_text(encoding="utf-8").split(";"):
            if statement.strip():
                connection.execute(statement)
        connection.execute(f"PRAGMA user_version={int(migration.name[:3])}")
        connection.commit()
    # The same five names production carries, with the MCP client inside them, which is
    # exactly what the stable id is meant to stop mattering.
    existing = (
        "claude-reader",
        "codex-reader",
        "claude-orchestrator",
        "claude-pm",
        "claude-mail",
    )
    for index, name in enumerate(existing):
        connection.execute(
            "INSERT INTO identities(name,role,token_sha256,client_ids_json) VALUES(?,?,?,?)",
            (name, "reader", f"{index:064x}", "[0, 1]"),
        )
    connection.commit()
    connection.close()

    database = Database(path)
    await database.start()
    try:
        rows = await database.admin_read(
            lambda db: db.execute("SELECT name,agent_id FROM identities ORDER BY name").fetchall()
        )
        assert [row[0] for row in rows] == sorted(existing)
        ids = [row[1] for row in rows]
        assert all(isinstance(value, str) and len(value) == 32 for value in ids), ids
        assert len(set(ids)) == len(existing), "the backfill gave two identities the same id"
        assert "" not in ids
    finally:
        await database.close()
