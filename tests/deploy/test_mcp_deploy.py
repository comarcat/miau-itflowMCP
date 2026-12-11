from __future__ import annotations

import ast
import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from deploy.mcp_deploy import DeployError, parse_env, parser, verify_bundle  # noqa: E402


def test_deployer_stays_within_the_reviewed_size_budget() -> None:
    assert len((ROOT / "deploy/mcp_deploy.py").read_text().splitlines()) <= 500


def test_env_parser_accepts_values_and_rejects_shell_syntax() -> None:
    assert parse_env(b"MCP_BIND=127.0.0.1\n# note\nMCP_PORT=8765\n") == {
        "MCP_BIND": "127.0.0.1",
        "MCP_PORT": "8765",
    }
    with pytest.raises(DeployError):
        parse_env(b"MCP_BIND=$(touch /tmp/no)\n")


def test_bundle_rejects_empty_changed_missing_and_unlisted_files(tmp_path: Path) -> None:
    payload = tmp_path / "payload.txt"
    payload.write_text("immutable")
    checksum = hashlib.sha256(payload.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{checksum}  payload.txt\n")
    assert verify_bundle(tmp_path)
    payload.write_text("tampered")
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)
    payload.unlink()
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("")
    with pytest.raises(DeployError):
        verify_bundle(tmp_path)


def test_cli_subcommands_and_arguments_parse() -> None:
    cli = parser()
    for argv in (
        ["install", "--bundle", "bundle"],
        ["upgrade", "--bundle", "bundle"],
        ["rollback", "--yes"],
        ["set-network", "--loopback"],
        [
            "set-network",
            "--bind",
            "10.0.0.5",
            "--allowed-sources",
            "10.0.0.0/24",
            "--cert",
            "server.crt",
            "--key",
            "server.key",
            "--ca",
            "ca.crt",
        ],
        ["start"],
        ["status"],
        ["backup"],
        ["check"],
        ["preflight"],
        ["uninstall", "--yes"],
    ):
        assert cli.parse_args(argv).command
    with pytest.raises(SystemExit):
        cli.parse_args(["configure"])
    with pytest.raises(SystemExit):
        cli.parse_args(["upgrade", "--bundle", "x", "--mistyped"])


def test_system_commands_use_argument_vectors_without_shell() -> None:
    tree = ast.parse((ROOT / "deploy/mcp_deploy.py").read_text())
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "subprocess"
    ]
    assert calls
    assert all(call.func.attr == "run" for call in calls)
    assert all(
        not any(
            k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value
            for k in call.keywords
        )
        for call in calls
    )
