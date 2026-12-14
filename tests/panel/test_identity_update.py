"""Step 6: change an existing identity's scopes and tool lists without losing it.

Before this, the only way to fix a typo in a project list was to revoke the agent and
enrol a new one, which minted a new ``agent_id`` and so broke the thread of its history
for the sake of one number. The point of these tests is what the edit does **not** do:
the token, the expiry and the stable id must come through untouched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import hash_token
from miautrix_itflow_mcp.models import ToolName, tools_for_identity

from .test_identity_lifecycle import _create, _identity, _login, _panel

pytestmark = pytest.mark.anyio


async def _patch(client: object, headers: dict[str, str], name: str, **fields: object) -> object:
    return await client.patch(  # type: ignore[attr-defined]
        f"/api/identities/{name}",
        json={"csrf_token": headers["X-CSRF-Token"], **fields},
        headers=headers,
    )


async def test_an_edit_changes_the_scope_and_keeps_the_credential(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        token = await _create(client, headers, "movable")
        before = await _identity(client, headers, "movable")

        response = await _patch(
            client,
            headers,
            "movable",
            role="orchestrator",
            client_ids=[0, 1],
            project_ids=[7],
        )
        assert response.status_code == 200, response.text

        after = await _identity(client, headers, "movable")
        assert after["role"] == "orchestrator"
        assert after["client_ids"] == [0, 1]
        assert after["project_ids"] == [7]
        # The three things an edit must never touch.
        assert after["agent_id"] == before["agent_id"]
        assert after["expires_at"] == before["expires_at"]
        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT token_sha256 FROM identities WHERE name='movable'"
            ).fetchone()[0]
        )
        assert stored == hash_token(token), "an edit changed the agent's token"


async def test_an_edit_can_narrow_the_tool_list_and_the_runtime_follows(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "narrowable")
        response = await _patch(
            client,
            headers,
            "narrowable",
            role="orchestrator",
            client_ids=[0],
            denied_tools=["resolve_work_package"],
        )
        assert response.status_code == 200, response.text

        snapshot = admin.snapshot
        assert snapshot is not None
        live = next(item for item in snapshot.current().identities if item.name == "narrowable")
        assert ToolName.RESOLVE_WORK_PACKAGE not in tools_for_identity(live)
        assert ToolName.CREATE_WORK_PACKAGE in tools_for_identity(live)


async def test_an_edit_can_clear_a_list_again(tmp_path: Path) -> None:
    """Narrowing must be reversible, or the panel becomes a one-way trap."""
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "widenable")
        await _patch(
            client,
            headers,
            "widenable",
            role="reader",
            client_ids=[0],
            denied_tools=["get_ticket"],
        )
        assert (await _identity(client, headers, "widenable"))["denied_tools"] == ["get_ticket"]

        response = await _patch(client, headers, "widenable", role="reader", client_ids=[0])
        assert response.status_code == 200, response.text
        assert (await _identity(client, headers, "widenable"))["denied_tools"] is None


async def test_an_edit_is_audited_with_the_before_and_the_after(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "traced")
        # An executor must name a scope -- the loader has always required it -- so the
        # edit names one. That rule is asserted on its own below.
        response = await _patch(
            client, headers, "traced", role="executor", client_ids=[0, 1], project_ids=[7]
        )
        assert response.status_code == 200, response.text

        detail = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit WHERE action='identity.updated' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        recorded = json.loads(detail)
        assert recorded["name"] == "traced"
        assert recorded["before"]["role"] == "reader"
        assert recorded["after"]["role"] == "executor"
        assert recorded["before"]["client_ids"] == [0]
        assert recorded["after"]["client_ids"] == [0, 1]
        assert len(recorded["agent_id"]) == 32


async def test_an_edit_cannot_create_an_executor_without_a_scope(tmp_path: Path) -> None:
    """The edit route validates with the same loader the service boots from.

    This is the reason it must: an executor with no project or ticket list is refused at
    load time, so a panel that accepted one would leave a saved configuration the service
    cannot start from -- found by this test, which first made exactly that edit.
    """
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "scopeless")
        response = await _patch(client, headers, "scopeless", role="executor", client_ids=[0])
        assert response.status_code == 400
        assert (await _identity(client, headers, "scopeless"))["role"] == "reader"


async def test_an_edit_of_an_unknown_identity_is_a_404(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await _patch(client, headers, "nobody", role="reader", client_ids=[0])
        assert response.status_code == 404


async def test_an_invalid_edit_changes_nothing(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "intact")
        for bad in (
            {"role": "superuser", "client_ids": [0]},
            {"role": "reader", "client_ids": "zero"},
            {"role": "reader", "client_ids": [0], "denied_tools": ["get_tickets"]},
            {"role": "reader", "client_ids": [0], "denied_tools": "get_ticket"},
        ):
            response = await _patch(client, headers, "intact", **bad)
            assert response.status_code == 400, bad
        row = await _identity(client, headers, "intact")
        assert row["role"] == "reader"
        assert row["client_ids"] == [0]
        assert row["denied_tools"] is None


async def test_an_edit_needs_a_session_and_a_csrf_token(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "guarded-edit")
        response = await client.patch(
            "/api/identities/guarded-edit",
            json={"role": "owner", "client_ids": [0]},
            headers={"Origin": headers["Origin"]},
        )
        assert response.status_code == 401
        assert (await _identity(client, headers, "guarded-edit"))["role"] == "reader"
