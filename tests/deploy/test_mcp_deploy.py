from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from deploy.mcp_deploy import (  # noqa: E402
    DeployError,
    Paths,
    System,
    isolation_paths,
    parse_env,
    parser,
    release_unit,
    verify_bundle,
)


def test_env_parser_accepts_values_and_rejects_shell_syntax() -> None:
    assert parse_env(b"MCP_BIND=127.0.0.1\n# note\nMCP_PORT=8765\n") == {
        "MCP_BIND": "127.0.0.1",
        "MCP_PORT": "8765",
    }
    with pytest.raises(DeployError):
        parse_env(b"MCP_BIND=$(touch /tmp/no)\n")


@pytest.mark.skipif(os.name == "nt", reason="server isolation paths are POSIX paths")
def test_isolation_paths_positive_control_and_release_unit_render(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    raw = (
        f"WEB_CONFIG_FILE={config}\nWEB_UPLOADS_DIR={uploads}\nMARIADB_SOCKET_DIR={sockets}\n"
    ).encode()
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    paths.etc.mkdir()
    (paths.etc / "server.env").write_bytes(raw)
    release = paths.base / "releases" / "release-0123456789abcdef"
    release.mkdir(parents=True)
    (release / "unit.service").write_text(
        "InaccessiblePaths=@WEB_CONFIG_FILE@ @WEB_UPLOADS_DIR@ @MARIADB_SOCKET_DIR@\n"
    )
    assert isolation_paths(System(paths), raw) == (str(config), str(uploads), str(sockets))
    rendered = release_unit(System(paths), release).decode()
    assert f"InaccessiblePaths={config} {uploads} {sockets}" in rendered
    config.unlink()
    with pytest.raises(DeployError):
        isolation_paths(System(paths), raw)


def test_isolation_check_rejects_missing_configured_paths(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    helper = ROOT / "deploy/check-isolation.py"
    base_env = os.environ.copy()
    base_env.update(
        {
            "WEB_CONFIG_FILE": str(config),
            "WEB_UPLOADS_DIR": str(uploads),
            "MARIADB_SOCKET_DIR": str(sockets),
        }
    )

    config.rename(config.with_name("config.php.missing"))
    result = subprocess.run(  # noqa: S603 -- fixed checked-in helper and interpreter.
        [sys.executable, str(helper)],
        env=base_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "does not exist" in result.stderr


def test_isolation_check_rejects_visible_itflow_paths(tmp_path: Path) -> None:
    config = tmp_path / "itflow/config.php"
    uploads = tmp_path / "itflow/uploads"
    sockets = tmp_path / "run/mysqld"
    config.parent.mkdir(parents=True)
    config.write_text("fake config")
    uploads.mkdir()
    sockets.mkdir(parents=True)
    result = subprocess.run(  # noqa: S603 -- fixed checked-in helper.
        [sys.executable, str(ROOT / "deploy/check-isolation.py")],
        env={
            **os.environ,
            "WEB_CONFIG_FILE": str(config),
            "WEB_UPLOADS_DIR": str(uploads),
            "MARIADB_SOCKET_DIR": str(sockets),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "readable" in result.stderr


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
