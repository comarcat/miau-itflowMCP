"""1.11: the panel view of who is holding what and what has not finished.

The roadmap asked for "sesiones, reservas y operaciones pendientes". Sessions and per
identity activity arrived in 1.7; this is the other half, and it answers the two questions
an operator actually asks while several agents are running: which tickets are claimed, and
which operations are stuck. Both come from this server's own store, so the view costs
ITFlow nothing and works even when ITFlow is down -- which is precisely when an operator
is looking.

The privacy rule is the same as everywhere else (D-41): bookkeeping yes, ITFlow content
no. A claim's intent is shown because an agent wrote it for this reader; an operation's
payload and result are not shown at all.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from .test_identity_lifecycle import _login, _panel

pytestmark = pytest.mark.anyio


async def _claim(admin: object, **overrides: object) -> None:
    values: dict[str, object] = {
        "ticket_id": 41,
        "identity": "agent-one",
        "agent_id": "AG-1",
        "client_id": 0,
        "project_id": 7,
        "minutes": 60,
        "intent": "Reading the logs",
    }
    values.update(overrides)
    await admin.database.claim_work(**values)  # type: ignore[attr-defined]


async def _coordination(client: httpx.AsyncClient) -> dict[str, list[dict[str, object]]]:
    response = await client.get("/api/coordination")
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_claim_appears_with_its_holder_and_deadline(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _claim(admin)

        body = await _coordination(client)
        assert len(body["claims"]) == 1
        claim = body["claims"][0]
        assert claim["ticket_id"] == 41
        assert claim["identity"] == "agent-one"
        assert claim["agent_id"] == "AG-1"
        assert claim["intent"] == "Reading the logs"
        assert claim["expired"] is False
        assert claim["handed_over_from"] is None


async def test_an_expired_claim_is_shown_and_marked(tmp_path: Path) -> None:
    """The tools hide it because it holds nothing; an operator still wants to see it."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _claim(admin)
        await admin.database.admin_write(  # type: ignore[attr-defined]
            lambda db: db.execute("UPDATE work_claims SET expires_at='2000-01-01T00:00:00+00:00'")
        )

        body = await _coordination(client)
        assert [claim["expired"] for claim in body["claims"]] == [True]
        # And the tools' own listing filters it, which is the behaviour this view departs
        # from on purpose.
        assert await admin.database.work_claims() == []  # type: ignore[attr-defined]


async def test_a_handover_shows_where_the_work_came_from(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _claim(admin)
        await admin.database.handover_work(  # type: ignore[attr-defined]
            ticket_id=41,
            identity="agent-one",
            to_identity="agent-two",
            minutes=30,
            intent="",
        )

        claim = (await _coordination(client))["claims"][0]
        assert claim["identity"] == "agent-two"
        assert claim["handed_over_from"] == "agent-one"
        assert claim["intent"] == "Reading the logs"


async def test_only_unfinished_operations_are_listed(tmp_path: Path) -> None:
    """Pending and unknown are open; succeeded and failed are history, and history is
    already in the audit tab."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        states = {
            "op-pending": "pending",
            "op-unknown": "unknown",
            "op-succeeded": "succeeded",
            "op-failed": "failed",
        }
        for operation_id, status in states.items():
            await admin.database.admin_write(  # type: ignore[attr-defined]
                lambda db, operation_id=operation_id, status=status: db.execute(
                    "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,"
                    "created_at,updated_at,client_id,project_id,ticket_id) "
                    "VALUES('agent-one',?,'add_internal_note','hash',?,"
                    "'2026-12-14T00:00:00+00:00','2026-12-14T00:00:00+00:00',0,7,41)",
                    (operation_id, status),
                )
            )

        body = await _coordination(client)
        assert {row["operation_id"] for row in body["operations"]} == {"op-pending", "op-unknown"}
        assert {row["status"] for row in body["operations"]} == {"pending", "unknown"}


async def test_no_payload_or_result_of_an_operation_is_exposed(tmp_path: Path) -> None:
    """D-41: the panel shows what is stuck, never what it said."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await admin.database.admin_write(  # type: ignore[attr-defined]
            lambda db: db.execute(
                "INSERT INTO operations(identity,operation_id,tool,payload_hash,status,"
                "result_json,error_message,created_at,updated_at,client_id) "
                "VALUES('agent-one','op-1','add_internal_note','secret-hash','unknown',"
                "'{\"secret\":\"client body text\"}','ITFlow said something private',"
                "'2026-12-14T00:00:00+00:00','2026-12-14T00:00:00+00:00',0)"
            )
        )

        response = await client.get("/api/coordination")
        assert response.status_code == 200
        assert "client body text" not in response.text
        assert "something private" not in response.text
        assert "secret-hash" not in response.text
        assert set(response.json()["operations"][0]) == {
            "identity",
            "operation_id",
            "tool",
            "status",
            "created_at",
            "updated_at",
            "client_id",
            "project_id",
            "ticket_id",
        }


async def test_the_view_needs_a_session(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        response = await client.get("/api/coordination")
        assert response.status_code == 401


async def test_reading_the_view_is_audited(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _claim(admin)
        await _coordination(client)

        rows = await admin.database.admin_read(  # type: ignore[attr-defined]
            lambda db: db.execute(
                "SELECT actor,action,detail_json FROM admin_audit WHERE action=?",
                ("coordination.read",),
            ).fetchall()
        )
        assert [dict(row) for row in rows] == [
            {
                "actor": "alpha",
                "action": "coordination.read",
                "detail_json": '{"claims":1,"operations":0}',
            }
        ]


async def test_the_view_does_not_touch_itflow(tmp_path: Path) -> None:
    """``_panel`` points at an address that does not resolve, so a request would raise."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _claim(admin)
        body = await _coordination(client)
        assert body["claims"] and body["operations"] == []
