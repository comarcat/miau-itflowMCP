from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_help_and_new_token_commands() -> None:
    help_result = subprocess.run(
        [sys.executable, "-m", "miautrix_itflow_mcp", "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_result.returncode == 0
    assert "new-token" in help_result.stdout

    token_result = subprocess.run(
        [sys.executable, "-m", "miautrix_itflow_mcp", "new-token"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert token_result.returncode == 0
    match = re.fullmatch(r"token=([0-9a-f]{64})\nsha256=([0-9a-f]{64})\n", token_result.stdout)
    assert match is not None
    assert hashlib.sha256(match.group(1).encode()).hexdigest() == match.group(2)
    assert token_result.stderr == ""


def test_check_command_validates_without_starting(tmp_path: Path) -> None:
    identity_file = tmp_path / "identities.toml"
    token_hash = hashlib.sha256(b"example-token").hexdigest()
    identity_file.write_text(
        "[[identity]]\n"
        'name = "reader"\n'
        'role = "reader"\n'
        f'token_sha256 = "{token_hash}"\n'
        "client_ids = [0]\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "ITFLOW_BASE_URL": "https://itflow.example.invalid",
            "ITFLOW_API_KEY": "fake-example-key",
            "MCP_IDENTITIES_FILE": str(identity_file),
            "MCP_STDIO_IDENTITY": "reader",
            "MCP_ALLOWED_CLIENT_IDS": "0",
            "MCP_DB_PATH": str(tmp_path / "operations.sqlite3"),
            "MCP_TRANSPORT": "stdio",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "miautrix_itflow_mcp", "check"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "Configuration is valid.\n"
    assert result.stderr == ""


def test_check_rejects_origin_wildcard_with_exit_two(tmp_path: Path) -> None:
    identity_file = tmp_path / "identities.toml"
    identity_file.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(b'fake-token').hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "ITFLOW_BASE_URL": "https://itflow.example.invalid",
            "ITFLOW_API_KEY": "fake-example-key",
            "MCP_IDENTITIES_FILE": str(identity_file),
            "MCP_STDIO_IDENTITY": "reader",
            "MCP_ALLOWED_CLIENT_IDS": "0",
            "MCP_DB_PATH": str(tmp_path / "db.sqlite3"),
            "MCP_ALLOWED_ORIGINS": "*",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "miautrix_itflow_mcp", "check"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "MCP_ALLOWED_ORIGINS" in result.stderr
    assert "*" not in result.stderr
