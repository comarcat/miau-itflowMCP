"""The endpoint enums are a closed list with no dangerous routes."""

from __future__ import annotations

import re

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint

FORBIDDEN = re.compile(r"approve|delete|close|archive|reopen|invoice|ticket_replies/update")

# The project stage exceptions and the owner's narrowly approved KB archive pair are
# enumerated one by one. This does not permit other archival paths or any delete route.
ALLOWED_DESPITE_PATTERN = frozenset(
    {
        "projects/archive.php",
        "projects/unarchive.php",
        "kb_articles/archive.php",
        "kb_articles/unarchive.php",
    }
)


def test_no_forbidden_path_in_any_enum() -> None:
    paths = [e.value for e in ReadEndpoint] + [e.value for e in WriteEndpoint]
    assert [p for p in paths if FORBIDDEN.search(p) and p not in ALLOWED_DESPITE_PATTERN] == []
    # Only explicitly approved reversible archive pairs are excepted.
    assert set(paths) >= ALLOWED_DESPITE_PATTERN
    assert "projects/complete.php" not in paths
    assert "projects/reopen.php" not in paths
    assert not any("delete" in p for p in paths)
    assert ReadEndpoint.CREDENTIALS.value == "credentials/read.php"
    assert WriteEndpoint.CREDENTIALS_CREATE.value == "credentials/create.php"
    assert WriteEndpoint.CREDENTIALS_UPDATE.value == "credentials/update.php"
    assert WriteEndpoint.KB_ARTICLES_CREATE.value == "kb_articles/create.php"
    assert WriteEndpoint.KB_ARTICLES_UPDATE.value == "kb_articles/update.php"
    assert WriteEndpoint.KB_ARTICLES_ARCHIVE.value == "kb_articles/archive.php"
    assert WriteEndpoint.KB_ARTICLES_UNARCHIVE.value == "kb_articles/unarchive.php"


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


def test_every_read_endpoint_has_a_pagination_key() -> None:
    """ERR-067: a missing entry here surfaces as an opaque internal error.

    ``read_all`` looks the endpoint up in ``_PRIMARY_KEYS`` to spot a page it has already
    seen. A new ``ReadEndpoint`` without an entry raises KeyError inside a generic
    ``except Exception``, so the caller is told "the read could not be completed" and
    nothing names the real cause. Adding an endpoint and forgetting the key is the whole
    failure, so the check is a contract rather than a convention.
    """
    from miautrix_itflow_mcp.client import _PRIMARY_KEYS

    missing = [endpoint.value for endpoint in ReadEndpoint if endpoint not in _PRIMARY_KEYS]
    assert missing == [], f"read endpoints with no pagination key: {missing}"
