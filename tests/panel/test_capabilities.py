"""W09 and W10: what an identity can really call, and what the API can really do.

Two different blind spots, both of which cost an operator an hour of guessing.

W09 is the set arithmetic. Since 1.7 an identity's tool set is its role's set,
intersected with an allowlist, minus a denial. The panel showed the three inputs and
left the operator to do the arithmetic -- which is exactly where a narrowing mistake
hides, because a typo in the allowlist silently removes a tool and every column still
looks right. The effective set is now computed by the same function the live policy
calls, so the column and the policy cannot disagree.

W10 is the API itself. A tool that answers "not found" because ITFlow has no endpoint
for it looks identical, from the panel, to one that answers "not found" because the
project is out of scope. The capability probe reports endpoint names and one word of
state each, and states the known gaps as a table rather than pretending to probe a
capability ITFlow never published.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from miautrix_itflow_mcp.endpoints import ReadEndpoint
from miautrix_itflow_mcp.models import ROLE_TOOLS, Identity, Role, ToolName, tools_for_identity

from .test_identity_lifecycle import _create, _identity, _login, _panel

pytestmark = pytest.mark.anyio


async def _create_with(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, **extra: Any
) -> None:
    response = await client.post(
        "/api/identities",
        json={
            "name": name,
            "role": "orchestrator",
            "client_ids": [0],
            "csrf_token": headers["X-CSRF-Token"],
            **extra,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text


# -------------------------------------------------------------- W09, effective tool set


async def test_an_unnarrowed_identity_publishes_exactly_its_role(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "plain")
        row = await _identity(client, headers, "plain")
        assert row["allowed_tools"] is None
        assert row["denied_tools"] is None
        assert row["effective_tools"] == sorted(tool.value for tool in ROLE_TOOLS[Role.READER])


async def test_an_allowlist_narrows_the_effective_set(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create_with(
            client,
            headers,
            "narrowed",
            allowed_tools=["get_ticket", "add_internal_note", "itflow_health"],
        )
        row = await _identity(client, headers, "narrowed")
        assert row["effective_tools"] == ["add_internal_note", "get_ticket", "itflow_health"]


async def test_a_denial_is_subtracted_from_the_effective_set(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create_with(client, headers, "denied", denied_tools=["resolve_work_package"])
        row = await _identity(client, headers, "denied")
        assert "resolve_work_package" not in row["effective_tools"]
        assert "update_work_package" in row["effective_tools"]
        assert len(row["effective_tools"]) == len(ROLE_TOOLS[Role.ORCHESTRATOR]) - 1


async def test_an_allowlist_cannot_widen_a_role(tmp_path: Path) -> None:
    """The panel must not advertise a tool the role never granted (I07)."""
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "greedy",
                "role": "reader",
                "client_ids": [0],
                # Every mutation a reader does not have.
                "allowed_tools": sorted(tool.value for tool in ToolName),
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 201, response.text
        row = await _identity(client, headers, "greedy")
        assert row["effective_tools"] == sorted(tool.value for tool in ROLE_TOOLS[Role.READER])


async def test_a_denial_beats_an_allowlist_that_names_the_same_tool(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create_with(
            client,
            headers,
            "contradictory",
            allowed_tools=["get_ticket", "add_internal_note"],
            denied_tools=["add_internal_note"],
        )
        row = await _identity(client, headers, "contradictory")
        assert row["effective_tools"] == ["get_ticket"]


async def test_the_column_agrees_with_the_policy_for_every_role(tmp_path: Path) -> None:
    """The panel calls the same resolver the live request does, so prove it for all."""
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        for role in Role:
            name = f"role-{role.value}"
            payload: dict[str, Any] = {
                "name": name,
                "role": role.value,
                "client_ids": [0],
                "csrf_token": headers["X-CSRF-Token"],
            }
            # An executor has always needed a project or ticket scope; the loader
            # refuses one without, so the fixture supplies it rather than working
            # around the rule.
            if role is Role.EXECUTOR:
                payload["project_ids"] = [1]
            response = await client.post("/api/identities", json=payload, headers=headers)
            assert response.status_code == 201, (role.value, response.text)
            row = await _identity(client, headers, name)
            expected = tools_for_identity(
                Identity(
                    name=name,
                    role=role,
                    client_ids=frozenset({0}),
                    project_ids=frozenset({1}) if role is Role.EXECUTOR else None,
                )
            )
            assert row["effective_tools"] == sorted(tool.value for tool in expected), role.value


# ------------------------------------------------------------ W10, capability diagnostic


async def test_the_capability_probe_reports_every_read_endpoint(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "probe-target")
        response = await client.post(
            "/api/capabilities",
            json={"identity": "probe-target", "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["identity"] == "probe-target"
        # The host is unreachable in tests; the point is that every probed endpoint got
        # one word of state and nothing else.
        # Derived, not listed: a read endpoint added later must appear here without a
        # test edit, and credentials must stay out.
        assert set(body["read_endpoints"]) == {
            endpoint.value for endpoint in ReadEndpoint if endpoint is not ReadEndpoint.CREDENTIALS
        }
        assert all(
            state in {"available", "missing", "denied", "unavailable", "unreachable"}
            for state in body["read_endpoints"].values()
        ), body["read_endpoints"]
        assert isinstance(body["duration_ms"], int)


async def test_the_probe_never_returns_a_credential_or_itflow_text(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "quiet")
        response = await client.post(
            "/api/capabilities",
            json={"identity": "quiet", "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200
        assert "FAKE-lifecycle-process-api-key" not in response.text
        assert "itflow.example.invalid" not in response.text


async def test_the_known_gaps_name_the_phase_endpoint_that_does_not_exist(
    tmp_path: Path,
) -> None:
    """W05: the panel is where an operator learns a gap is ITFlow's, not ours."""
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "gaps")
        response = await client.post(
            "/api/capabilities",
            json={"identity": "gaps", "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        gaps = response.json()["known_gaps"]
        assert all({"capability", "state", "detail"} == set(gap) for gap in gaps)
        capabilities = {gap["capability"] for gap in gaps}
        assert "project phases" in capabilities
        assert "delete a project" in capabilities
        phases = next(gap for gap in gaps if gap["capability"] == "project phases")
        assert "no phase endpoint" in phases["detail"]


async def test_the_probe_on_an_unknown_identity_is_a_404(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/capabilities",
            json={"identity": "ghost", "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 404


async def test_the_probe_without_an_identity_is_a_400(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/capabilities",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 400


async def test_the_probe_needs_a_session_and_a_csrf_token(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "guarded-probe")

        async with httpx.AsyncClient(
            transport=client._transport,
            base_url=str(client.base_url),
        ) as anonymous:
            unauthenticated = await anonymous.post(
                "/api/capabilities",
                json={"identity": "guarded-probe"},
                headers={"Origin": headers["Origin"]},
            )
        assert unauthenticated.status_code == 401

        without_csrf = await client.post(
            "/api/capabilities",
            json={"identity": "guarded-probe"},
            headers={"Origin": headers["Origin"]},
        )
        # 401, not 403: every rejected request looks the same from outside.
        assert without_csrf.status_code == 401


async def test_the_probe_is_recorded_in_the_admin_audit(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "audited-probe")
        await client.post(
            "/api/capabilities",
            json={"identity": "audited-probe", "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        detail = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit "
                "WHERE action='capabilities.read' ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        recorded = json.loads(detail)
        assert set(recorded) == {"name", "available"}
        assert recorded["name"] == "audited-probe"
        assert isinstance(recorded["available"], int)
