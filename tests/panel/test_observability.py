"""1.12: metrics, audit export and a diagnostic bundle, in the panel.

Three screens an operator needs and did not have. What they share is the rule that
decides what may appear on them: bookkeeping yes, ITFlow content and secrets never
(D-41). The assertions that matter most here are the two negative ones --
:func:`test_the_bundle_carries_no_secret_in_any_form` and
:func:`test_the_export_carries_the_grid_columns_and_no_free_text` -- because a bundle and
an export are, by design, files that leave this machine.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from .test_identity_lifecycle import _login, _panel

pytestmark = pytest.mark.anyio

_API_KEY = "FAKE-lifecycle-process-api-key"
"""The key ``_panel`` configures. If it appears in a response, the projection leaked."""


async def _audited(
    admin: object, *, tool: str, outcome: str = "ok", duration_ms: int = 10, **extra: object
) -> None:
    """Write one audit row directly, which is what the metrics read."""
    fields: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "identity": "agent-one",
        "agent_id": None,
        "tool": tool,
        "operation_id": None,
        "payload_hash": None,
        "client_id": 1,
        "project_id": None,
        "ticket_id": None,
        "entity_id": None,
        "outcome": outcome,
        "error_code": None,
        "correlation_id": None,
        "duration_ms": duration_ms,
    }
    fields.update(extra)
    await admin.database.audit_call(**fields)  # type: ignore[attr-defined]


async def _metrics(client: httpx.AsyncClient, **params: object) -> dict[str, object]:
    response = await client.get("/api/metrics", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


# --- metrics -----------------------------------------------------------------------


async def test_metrics_count_what_the_audit_recorded(tmp_path: Path) -> None:
    """The numbers are a question asked of the audit, not a separate counter."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _audited(admin, tool="list_clients", duration_ms=5)
        await _audited(admin, tool="list_clients", duration_ms=9)
        await _audited(admin, tool="get_ticket", outcome="denied", error_code="forbidden")

        body = await _metrics(client, window_hours=24 * 400)

        totals = body["totals"]
        assert isinstance(totals, dict)
        # The login itself is not an MCP call, so only the three seeded rows count.
        assert totals["calls"] == 3
        assert totals["failures"] == 1
        by_tool = {row["tool"]: row for row in body["by_tool"]}  # type: ignore[union-attr]
        assert by_tool["list_clients"]["calls"] == 2
        assert by_tool["list_clients"]["failures"] == 0
        assert by_tool["get_ticket"]["failures"] == 1
        assert {row["error_code"] for row in body["by_error_code"]} == {"forbidden"}  # type: ignore[union-attr]


async def test_the_p95_reports_the_tail_and_not_the_mean(tmp_path: Path) -> None:
    """Ten fast calls and one slow one must not average out to looking healthy."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        for _ in range(10):
            await _audited(admin, tool="list_clients", duration_ms=10)
        await _audited(admin, tool="list_clients", duration_ms=12000)

        body = await _metrics(client, window_hours=24 * 400)
        row = next(row for row in body["by_tool"] if row["tool"] == "list_clients")  # type: ignore[union-attr]
        assert row["p95_ms"] == 12000
        assert row["max_ms"] == 12000


async def test_a_window_excludes_what_falls_outside_it(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        old_enough = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        await _audited(admin, tool="list_clients", timestamp=old_enough)

        recent = await _metrics(client, window_hours=1)
        assert recent["totals"]["calls"] == 0  # type: ignore[index]
        everything = await _metrics(client, window_hours=24 * 400)
        assert everything["totals"]["calls"] == 1  # type: ignore[index]


async def test_an_out_of_range_window_is_refused(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        await _login(client)
        for value in ("0", "-5", "nonsense", str(24 * 400 + 1)):
            response = await client.get("/api/metrics", params={"window_hours": value})
            assert response.status_code == 400, value


async def test_metrics_need_a_session(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        for path in ("/api/metrics", "/api/audit/export", "/api/diagnostics"):
            response = await client.get(path)
            assert response.status_code == 401, path


async def test_reading_the_metrics_is_itself_audited(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _metrics(client, window_hours=12)

        rows = await admin.database.admin_read(  # type: ignore[attr-defined]
            lambda db: [
                dict(row)
                for row in db.execute(
                    "SELECT action,detail_json FROM admin_audit WHERE action='metrics.read'"
                ).fetchall()
            ]
        )
        assert rows == [{"action": "metrics.read", "detail_json": '{"window_hours":12}'}]


# --- audit export ------------------------------------------------------------------


async def test_the_export_carries_the_grid_columns_and_no_free_text(tmp_path: Path) -> None:
    """The assertion that matters most for the export.

    ``detail_json`` is the one audit column holding text a human typed, and an export is a
    file that gets mailed around. The grid may show it on screen to a logged-in
    administrator; the download does not carry it.
    """
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _audited(admin, tool="list_clients")

        response = await client.get("/api/audit/export", params={"format": "csv"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/csv")
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["cache-control"] == "no-store"

        rows = list(csv.DictReader(io.StringIO(response.text)))
        assert rows, "the export was empty"
        assert set(rows[0]) == {
            "id",
            "timestamp",
            "identity",
            "agent_id",
            "tool",
            "operation_id",
            "client_id",
            "project_id",
            "ticket_id",
            "entity_id",
            "outcome",
            "error_code",
            "correlation_id",
            "duration_ms",
        }
        assert "detail_json" not in response.text
        assert "payload" not in response.text
        assert headers["X-CSRF-Token"] not in response.text


async def test_the_export_also_speaks_json_lines(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _audited(admin, tool="list_clients")
        await _audited(admin, tool="get_ticket")

        response = await client.get("/api/audit/export", params={"format": "jsonl"})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/x-ndjson")
        lines = [json.loads(line) for line in response.text.splitlines() if line]
        assert len(lines) == 2
        assert {line["tool"] for line in lines} == {"list_clients", "get_ticket"}


async def test_an_unknown_format_or_limit_is_refused(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        await _login(client)
        for params in (
            {"format": "xlsx"},
            {"format": "csv", "limit": "0"},
            {"format": "csv", "limit": "50001"},
            {"format": "csv", "limit": "lots"},
        ):
            response = await client.get("/api/audit/export", params=params)
            assert response.status_code == 400, params


async def test_the_export_is_audited_with_its_row_count(tmp_path: Path) -> None:
    """Taking a copy of the audit is exactly what the audit exists to record."""
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await _audited(admin, tool="list_clients")

        await client.get("/api/audit/export", params={"format": "jsonl"})

        rows = await admin.database.admin_read(  # type: ignore[attr-defined]
            lambda db: [
                dict(row)
                for row in db.execute(
                    "SELECT action,detail_json FROM admin_audit WHERE action='audit.exported'"
                ).fetchall()
            ]
        )
        assert rows == [{"action": "audit.exported", "detail_json": '{"format":"jsonl","rows":1}'}]


# --- diagnostic bundle ---------------------------------------------------------------


async def test_the_bundle_carries_no_secret_in_any_form(tmp_path: Path) -> None:
    """The assertion that matters most in this file.

    Not the value, not a prefix, not a length: whether it is configured, and nothing else.
    """
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)

        response = await client.get("/api/diagnostics")
        assert response.status_code == 200, response.text
        body = response.text
        for leaked in (_API_KEY, _API_KEY[:8], headers["X-CSRF-Token"]):
            assert leaked not in body, leaked
        parsed = response.json()
        configuration = parsed["configuration"]
        assert configuration["itflow_api_key_configured"] is True
        assert configuration["itflow_decrypt_password_configured"] is False
        assert "itflow_api_key" not in configuration
        assert "itflow_decrypt_password" not in configuration
        # No identity token or hash ever, either.
        assert "token" not in json.dumps(parsed["identities"])


async def test_the_bundle_says_what_an_outsider_needs_to_diagnose(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        await _login(client)

        parsed = (await client.get("/api/diagnostics")).json()
        assert parsed["server"]["version"]
        assert parsed["server"]["sqlite"]
        assert parsed["configuration"]["transport"] == "http"
        assert parsed["configuration"]["read_only"] is False
        assert parsed["configuration"]["log_format"] in {"text", "json"}
        assert parsed["database"]["user_version"] >= 9
        assert "audit" in parsed["database"]["tables"]
        assert "work_claims" in parsed["database"]["tables"]
        assert parsed["tools"]["total"] >= 41
        names = {identity["name"] for identity in parsed["identities"]}
        assert "seed" in names
        assert all(identity["effective_tools"] >= 1 for identity in parsed["identities"])


async def test_the_bundle_downloads_as_a_file_when_asked(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        await _login(client)

        response = await client.get("/api/diagnostics", params={"download": "1"})
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert "mcp-diagnostics-" in response.headers["content-disposition"]
        assert response.headers["cache-control"] == "no-store"
        assert json.loads(response.text)["server"]["version"]


async def test_reading_the_bundle_is_audited(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        await _login(client)
        await client.get("/api/diagnostics")

        rows = await admin.database.admin_read(  # type: ignore[attr-defined]
            lambda db: [
                dict(row)
                for row in db.execute(
                    "SELECT action,detail_json FROM admin_audit WHERE action='diagnostics.read'"
                ).fetchall()
            ]
        )
        assert rows == [{"action": "diagnostics.read", "detail_json": '{"identities":1}'}]


async def test_none_of_the_three_views_touches_itflow(tmp_path: Path) -> None:
    """``_panel`` points at an unresolvable host; a view that called out would fail."""
    async with _panel(tmp_path) as (_admin, client):
        await _login(client)
        for path, params in (
            ("/api/metrics", {}),
            ("/api/audit/export", {"format": "csv"}),
            ("/api/diagnostics", {}),
        ):
            response = await client.get(path, params=params)
            assert response.status_code == 200, path
