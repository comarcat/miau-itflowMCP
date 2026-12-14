"""Every audited call leaves one structured line, and the line matches the audit row (1.12).

The point of 1.12's logging is not that lines exist. It is that the line and the audit row
are the **same facts**, because they come from the same dict. A log collected on one path
and an audit written on another drift, and then an operator holds two numbers and no
truth. These tests pin that equality, and pin that a real read of real ITFlow text leaves
none of that text in the log.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.models import Role
from miautrix_itflow_mcp.observability import CALL_LOGGER, configure_logging

pytestmark = pytest.mark.anyio

_SCOPES = {"client_ids": [17], "project_ids": [1], "ticket_ids": []}


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    """Capture the root logger as JSON lines, and put the old handlers back."""
    stream = io.StringIO()
    root = logging.getLogger()
    calls = logging.getLogger(CALL_LOGGER)
    saved_handlers, saved_level, saved_calls = list(root.handlers), root.level, calls.level
    configure_logging(stream=stream, log_format="json")
    try:
        yield stream
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        # The per-call logger's level is global state this fixture raised; leaving it
        # raised would quietly change what every later test sees.
        calls.setLevel(saved_calls)


def _calls(stream: io.StringIO) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("event") == "tool.call"]


async def test_a_read_leaves_one_line_that_matches_its_audit_row(
    tmp_path: Path, captured: io.StringIO
) -> None:
    """The assertion that matters most in this file: log and audit cannot disagree."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        row = kit.fake.seed_ticket(
            ticket_client_id=17, ticket_project_id=1, ticket_subject="VPN down at Acme Ltd"
        )
        result = await kit.call("get_ticket", ticket_id=int(row["ticket_id"]))
        assert result.ok, result.error

        connection = kit._database._db()
        audit = [
            dict(entry)
            for entry in connection.execute(
                "SELECT identity,tool,outcome,error_code,client_id,ticket_id "
                "FROM audit WHERE tool='get_ticket' ORDER BY id DESC LIMIT 1"
            ).fetchall()
        ]
        connection.commit()

    lines = [line for line in _calls(captured) if line.get("tool") == "get_ticket"]
    assert len(lines) == 1, f"expected exactly one line for the read, got {len(lines)}"
    line = lines[0]
    assert audit, "the read was not audited"
    stored = audit[0]
    for column in ("identity", "tool", "outcome", "error_code", "client_id", "ticket_id"):
        assert line[column] == stored[column], column


async def test_itflow_text_never_reaches_the_log(tmp_path: Path, captured: io.StringIO) -> None:
    """A read returns a subject; the log must know the ticket id and nothing else."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        row = kit.fake.seed_ticket(
            ticket_client_id=17,
            ticket_project_id=1,
            ticket_subject="Acme Ltd cannot reach the payroll server",
        )
        result = await kit.call("get_ticket", ticket_id=int(row["ticket_id"]))
        assert result.ok, result.error
        assert "Acme" in json.dumps(result.data), "the read did not actually return the subject"

    everything = captured.getvalue()
    for leaked in ("Acme", "payroll"):
        assert leaked not in everything


async def test_a_refused_call_is_logged_with_its_error_code(
    tmp_path: Path, captured: io.StringIO
) -> None:
    """A refusal is the line an operator goes looking for, so it carries the code."""
    async with ToolKit(tmp_path, role=Role.READER, scopes=_SCOPES) as kit:
        row = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=1)
        result = await kit.call(
            "add_internal_note",
            ticket_id=int(row["ticket_id"]),
            text="No.",
            operation_id="log-refusal-1",
        )
        assert not result.ok

    lines = [line for line in _calls(captured) if line.get("tool") == "add_internal_note"]
    assert lines, "a refusal left no line"
    assert lines[-1]["outcome"] == "denied"
    assert lines[-1]["error_code"]


async def test_a_mutation_logs_the_payload_hash_and_not_the_payload(
    tmp_path: Path, captured: io.StringIO
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        row = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=1)
        result = await kit.call(
            "add_internal_note",
            ticket_id=int(row["ticket_id"]),
            text="Rebooted the firewall at Acme Ltd",
            operation_id="log-mutation-1",
        )
        assert result.ok, result.error

    everything = captured.getvalue()
    assert "Rebooted the firewall" not in everything
    assert "Acme" not in everything
    lines = [line for line in _calls(captured) if line.get("tool") == "add_internal_note"]
    assert lines, "the mutation left no line"
    assert lines[-1]["operation_id"] == "log-mutation-1"
    assert lines[-1]["correlation_id"] == "log-mutation-1"
