"""I10 and I11: what each agent last did, and whether its credential still works.

Until now the panel could say an identity existed but not whether it was alive. An
operator looking at ten agents had no way to tell the one that stopped working last week
from the one that was never used, and no way to check a credential without issuing a new
token and watching the agent fail.

I10 is deliberately computed from the operations audit rather than from a counter: a
counter is a second number that can disagree with the audit, and the audit is the record
that matters.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from .test_identity_lifecycle import _create, _identity, _login, _panel

pytestmark = pytest.mark.anyio


async def _record(admin: Any, identity: str, when: str, outcome: str = "allowed") -> None:
    await admin.database.admin_write(
        lambda db: (
            db.execute(
                "INSERT INTO audit(timestamp,identity,tool,outcome,duration_ms) VALUES(?,?,?,?,?)",
                (when, identity, "get_ticket", outcome, 5),
            )
            is not None
        )
    )


# ------------------------------------------------------------------- I10, last activity


async def test_an_identity_that_never_called_anything_reads_as_never(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "idle")
        row = await _identity(client, headers, "idle")
        assert row["last_seen"] is None
        assert row["operations"] == 0
        assert row["denied"] == 0


async def test_last_activity_matches_the_newest_audit_row(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "busy")
        newest = datetime.now(UTC).isoformat()
        older = (datetime.now(UTC) - timedelta(days=3)).isoformat()
        await _record(admin, "busy", older)
        await _record(admin, "busy", newest)
        await _record(admin, "busy", older)

        row = await _identity(client, headers, "busy")
        assert row["last_seen"] == newest, "the panel did not report max(timestamp)"
        assert row["operations"] == 3


async def test_denials_are_counted_separately(tmp_path: Path) -> None:
    """An agent whose calls are mostly refused is a misconfiguration worth seeing."""
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "refused")
        now = datetime.now(UTC).isoformat()
        await _record(admin, "refused", now)
        await _record(admin, "refused", now, outcome="denied")
        await _record(admin, "refused", now, outcome="denied")

        row = await _identity(client, headers, "refused")
        assert row["operations"] == 3
        assert row["denied"] == 2


async def test_one_agents_activity_is_not_attributed_to_another(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "alpha")
        await _create(client, headers, "beta")
        await _record(admin, "alpha", datetime.now(UTC).isoformat())

        assert (await _identity(client, headers, "alpha"))["operations"] == 1
        assert (await _identity(client, headers, "beta"))["operations"] == 0
        assert (await _identity(client, headers, "beta"))["last_seen"] is None


# ---------------------------------------------------------------- I11, connection test


async def test_the_connection_test_reports_a_verdict_and_never_the_credential(
    tmp_path: Path,
) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "probed")

        response = await client.post(
            "/api/identities/probed/test",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        # The host is unreachable in tests, which is itself a legitimate verdict: what
        # matters is that it is one of the fixed words and carries no secret.
        assert body["verdict"] in {"ok", "unauthorized", "unreachable", "error"}
        assert isinstance(body["duration_ms"], int)
        text = response.text
        assert "FAKE-lifecycle-process-api-key" not in text
        assert "api_key" not in text and "token" not in text

        detail = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit "
                "WHERE action='identity.connection_tested' ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        recorded = json.loads(detail)
        assert recorded["name"] == "probed"
        assert set(recorded) == {"name", "verdict", "duration_ms"}


async def test_the_connection_test_on_an_unknown_identity_is_a_404(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities/ghost/test",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 404


async def test_the_connection_test_needs_a_session_and_a_csrf_token(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "guarded")

        async with httpx.AsyncClient(
            # A deliberately session-less client over the same transport.
            transport=client._transport,
            base_url=str(client.base_url),
        ) as anonymous:
            unauthenticated = await anonymous.post(
                "/api/identities/guarded/test",
                json={},
                headers={"Origin": headers["Origin"]},
            )
        assert unauthenticated.status_code == 401

        without_csrf = await client.post(
            "/api/identities/guarded/test",
            json={},
            headers={"Origin": headers["Origin"]},
        )
        # 401, not 403: the panel answers every rejected request the same way, so a
        # caller cannot tell a missing session from a missing CSRF token.
        assert without_csrf.status_code == 401
