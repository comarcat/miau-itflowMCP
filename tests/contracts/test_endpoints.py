"""The endpoint enums are a closed list with no dangerous routes."""

from __future__ import annotations

import re

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint

FORBIDDEN = re.compile(r"approve|delete|close|archive|reopen|invoice|ticket_replies/update")


def test_no_forbidden_path_in_any_enum() -> None:
    paths = [e.value for e in ReadEndpoint] + [e.value for e in WriteEndpoint]
    assert [p for p in paths if FORBIDDEN.search(p)] == []
    assert ReadEndpoint.CREDENTIALS.value == "credentials/read.php"
    assert WriteEndpoint.CREDENTIALS_CREATE.value == "credentials/create.php"
    assert WriteEndpoint.CREDENTIALS_UPDATE.value == "credentials/update.php"


def test_reads_are_read_php_and_writes_are_not() -> None:
    assert all(e.value.endswith("/read.php") for e in ReadEndpoint)
    assert not any(e.value.endswith("/read.php") for e in WriteEndpoint)


def test_replies_can_be_created_and_read_but_never_updated() -> None:
    assert WriteEndpoint("ticket_replies/create.php")
    assert ReadEndpoint("ticket_replies/read.php")
    all_values = {e.value for e in ReadEndpoint} | {e.value for e in WriteEndpoint}
    assert "ticket_replies/update.php" not in all_values


def test_approvals_can_only_be_created() -> None:
    approvals = {e.value for e in WriteEndpoint if e.value.startswith("task_approvals/")}
    assert approvals == {"task_approvals/create.php"}
