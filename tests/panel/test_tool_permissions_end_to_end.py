"""I07 from the panel to the running policy: a narrowed identity stays narrowed.

The policy tests prove widening is impossible in the data model. These prove the lists
survive the trip: enrolled through the panel, written to SQLite, read back into the live
runtime, and still enforced there. A rule that only exists in the database enforces
nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import validate_identity_mapping
from miautrix_itflow_mcp.models import ROLE_TOOLS, Role, ToolName, tools_for_identity

from .test_identity_lifecycle import _identity, _login, _panel

pytestmark = pytest.mark.anyio

_BASE = {
    "name": "narrowed",
    "role": "orchestrator",
    "token_sha256": "a" * 64,
    "client_ids": [0],
}


def test_the_loader_accepts_known_tool_names() -> None:
    identities, _credentials, problems = validate_identity_mapping(
        {"identity": [{**_BASE, "denied_tools": ["resolve_work_package", "complete_task"]}]}
    )
    assert problems == ()
    assert identities[0].denied_tools == {ToolName.RESOLVE_WORK_PACKAGE, ToolName.COMPLETE_TASK}
    assert identities[0].allowed_tools is None


def test_the_loader_refuses_an_unknown_tool_name_by_name() -> None:
    """A typo must be loud: silently ignored, a denial stops denying and looks fine."""
    _identities, _credentials, problems = validate_identity_mapping(
        {"identity": [{**_BASE, "denied_tools": ["resolve_work_packages"]}]}
    )
    assert problems
    assert any("resolve_work_packages" in problem for problem in problems), problems


def test_the_loader_refuses_a_list_that_is_not_a_list_of_strings() -> None:
    for value in ("resolve_work_package", [1, 2], {"a": 1}):
        _identities, _credentials, problems = validate_identity_mapping(
            {"identity": [{**_BASE, "allowed_tools": value}]}
        )
        assert problems, value


def test_a_loaded_identity_is_narrowed_and_not_widened() -> None:
    identities, _credentials, problems = validate_identity_mapping(
        {
            "identity": [
                {**_BASE, "role": "reader", "allowed_tools": [tool.value for tool in ToolName]}
            ]
        }
    )
    assert problems == ()
    assert tools_for_identity(identities[0]) == ROLE_TOOLS[Role.READER]


async def test_the_panel_enrols_a_narrowed_identity_and_the_runtime_enforces_it(
    tmp_path: Path,
) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "no-closing",
                "role": "orchestrator",
                "client_ids": [0],
                "denied_tools": ["resolve_work_package", "complete_task"],
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 201, response.text

        listed = await _identity(client, headers, "no-closing")
        assert listed["denied_tools"] == ["resolve_work_package", "complete_task"]
        assert listed["allowed_tools"] is None

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT denied_tools_json FROM identities WHERE name='no-closing'"
            ).fetchone()[0]
        )
        assert json.loads(stored) == ["resolve_work_package", "complete_task"]

        # And the live runtime, not just the row, refuses the two tools.
        snapshot = admin.snapshot
        assert snapshot is not None
        live = next(item for item in snapshot.current().identities if item.name == "no-closing")
        granted = tools_for_identity(live)
        assert ToolName.RESOLVE_WORK_PACKAGE not in granted
        assert ToolName.COMPLETE_TASK not in granted
        assert ToolName.CREATE_WORK_PACKAGE in granted


async def test_the_panel_refuses_an_unknown_tool_without_enrolling_anything(
    tmp_path: Path,
) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "typo",
                "role": "orchestrator",
                "client_ids": [0],
                "denied_tools": ["resolve_work_packages"],
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 400
        listed = await client.get("/api/identities", headers=headers)
        assert all(item["name"] != "typo" for item in listed.json()["identities"])


async def test_an_allowlist_from_the_panel_cannot_widen_a_reader(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "hopeful",
                "role": "reader",
                "client_ids": [0],
                "allowed_tools": ["get_ticket", "create_task", "resolve_work_package"],
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        # The request is accepted: naming a tool the role lacks is not an error, it is
        # simply ineffective. What must never happen is the tool becoming callable.
        assert response.status_code == 201, response.text
        snapshot = admin.snapshot
        assert snapshot is not None
        live = next(item for item in snapshot.current().identities if item.name == "hopeful")
        assert tools_for_identity(live) == {ToolName.GET_TICKET}


async def test_narrowing_is_recorded_in_the_administration_audit(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await client.post(
            "/api/identities",
            json={
                "name": "audited-narrow",
                "role": "orchestrator",
                "client_ids": [0],
                "denied_tools": ["resolve_work_package"],
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        detail = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit WHERE action='identity.created' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        recorded = json.loads(detail)
        assert recorded["denied_tools"] == ["resolve_work_package"]
