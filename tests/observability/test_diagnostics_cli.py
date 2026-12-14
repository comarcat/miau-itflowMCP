"""1.12: the diagnostic bundle from the command line, with the panel out of the picture.

The panel serves the same bundle, but a panel needs the HTTP listener up, an administrator
account and a browser. The command needs none of those, which is the point: the moments
somebody wants a bundle overlap heavily with the moments the panel cannot be reached.

The assertion that matters most here is
:func:`test_the_bundle_builds_when_the_database_is_the_broken_part`. A diagnostic that
refuses to run because the thing it was meant to diagnose is broken is not a diagnostic.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from miautrix_itflow_mcp.__main__ import main
from miautrix_itflow_mcp.storage import Database

pytestmark = pytest.mark.anyio

_API_KEY = "FAKE-diagnostics-cli-api-key"
_TOKEN_HASH = "9" * 64


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: str) -> Path:
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='probe'\nrole='reader'\n"
        f"token_sha256='{_TOKEN_HASH}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "ops.sqlite3"
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_HOST_HEADER": "itflow.example.invalid",
        "ITFLOW_API_KEY": _API_KEY,
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "probe",
        "MCP_ALLOWED_CLIENT_IDS": "0,1",
        "MCP_DB_PATH": str(database_path),
    }
    environment.update(overrides)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["miautrix-itflow-mcp", "diagnostics"])
    return database_path


def _bundle(capsys: pytest.CaptureFixture[str]) -> dict[str, object]:
    parsed = json.loads(capsys.readouterr().out)
    assert isinstance(parsed, dict)
    return parsed


async def test_the_bundle_builds_when_the_database_is_the_broken_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The assertion that matters most in this file.

    No database file at all: the command still answers 0, and every database fact comes
    back as ``None`` instead of the whole bundle failing.
    """
    _configure(monkeypatch, tmp_path)

    assert main() == 0

    bundle = _bundle(capsys)
    assert bundle["database"] == {
        "user_version": None,
        "tables": None,
        "audit_rows": None,
        "admin_audit_rows": None,
        "operations_rows": None,
        "oldest_audit_at": None,
        "newest_audit_at": None,
    }
    assert bundle["server"]["version"]  # type: ignore[index]


async def test_the_bundle_reads_a_real_database_without_changing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database_path = _configure(monkeypatch, tmp_path)
    database = Database(database_path)
    await database.start()
    await database.close()
    before = database_path.stat().st_mtime_ns

    assert main() == 0

    bundle = _bundle(capsys)
    schema = bundle["database"]
    assert isinstance(schema, dict)
    assert schema["user_version"] == 10
    assert "work_claims" in schema["tables"]  # type: ignore[operator]
    assert schema["audit_rows"] == 0
    # Opened read-only on purpose: producing a bundle must never be the thing that
    # changes state on a server somebody is already worried about.
    assert database_path.stat().st_mtime_ns == before


async def test_no_secret_reaches_standard_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A bundle is printed, redirected and pasted into tickets."""
    _configure(monkeypatch, tmp_path)

    assert main() == 0

    output = capsys.readouterr().out
    assert _API_KEY not in output
    assert _API_KEY[:8] not in output
    assert _TOKEN_HASH not in output
    parsed = json.loads(output)
    configuration = parsed["configuration"]
    assert configuration["itflow_api_key_configured"] is True
    assert configuration["itflow_decrypt_password_configured"] is False


async def test_the_bundle_reports_the_log_format_in_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Which is the first thing to check when the log does not look as expected."""
    _configure(monkeypatch, tmp_path, MCP_LOG_FORMAT="json")

    assert main() == 0

    assert _bundle(capsys)["configuration"]["log_format"] == "json"  # type: ignore[index]


async def test_a_bundle_still_comes_out_when_the_configuration_will_not_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A configuration that will not load is one of the main reasons to want a bundle.

    The exit code is still 2 -- the configuration really is broken and a script must see
    that -- but the bundle goes to stdout and the reason to stderr, so redirecting stdout
    to a file gives a usable artefact in this case too.
    """
    _configure(monkeypatch, tmp_path)
    monkeypatch.delenv("ITFLOW_BASE_URL")

    assert main() == 2

    captured = capsys.readouterr()
    assert "ITFLOW_BASE_URL" in captured.err
    bundle = json.loads(captured.out)
    assert bundle["server"]["version"]
    assert bundle["configuration"]["transport"] is None
    assert bundle["configuration"]["itflow_api_key_configured"] is False
    assert bundle["identities"] == []
    # With no settings the database path comes from the environment instead. Here that
    # file does not exist yet, so the facts are null rather than the bundle failing.
    assert bundle["database"]["user_version"] is None


async def test_an_unknown_log_format_is_a_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The fallback keeps the server running; the validator still names the typo."""
    _configure(monkeypatch, tmp_path, MCP_LOG_FORMAT="yaml")

    assert main() == 2

    assert "MCP_LOG_FORMAT" in capsys.readouterr().err


async def test_the_identity_shape_is_reported_without_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _configure(monkeypatch, tmp_path)

    assert main() == 0

    identities = _bundle(capsys)["identities"]
    assert isinstance(identities, list)
    assert len(identities) == 1
    identity = identities[0]
    assert identity["name"] == "probe"
    assert identity["role"] == "reader"
    assert identity["client_ids"] == [0]
    assert identity["effective_tools"] >= 1
    assert not any("token" in key or "hash" in key for key in identity)
