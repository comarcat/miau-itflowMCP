from __future__ import annotations

import ast
import hashlib
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from deploy.database_helper import _HASH_CHUNK_SIZE, _sha256_file  # noqa: E402
from deploy.database_helper import _parser as database_helper_parser  # noqa: E402
from deploy.mcp_deploy import (  # noqa: E402
    BootGuardDenied,
    DeployError,
    Paths,
    System,
    backup,
    boot_guard,
    isolation_paths,
    parse_env,
    parser,
    release_unit,
    service_check,
    verify_bundle,
)

sys.path.insert(0, str(ROOT / "src"))
from miautrix_itflow_mcp.__main__ import _parser as server_parser  # noqa: E402


def test_database_hash_streams_a_large_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = tmp_path / "large-backup.sqlite3"
    payload.write_bytes(os.urandom(_HASH_CHUNK_SIZE * 3 + 17))
    read_sizes: list[int] = []
    expected = hashlib.sha256(payload.read_bytes()).hexdigest()
    original_open = Path.open

    class TrackingReader:
        def __init__(self, wrapped: Any) -> None:
            self.wrapped = wrapped

        def __enter__(self) -> TrackingReader:
            return self

        def __exit__(self, *args: Any) -> Any:
            return self.wrapped.__exit__(*args)

        def read(self, size: int) -> bytes:
            read_sizes.append(size)
            return self.wrapped.read(size)

    def tracked_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        stream = original_open(path, *args, **kwargs)
        return TrackingReader(stream) if path == payload else stream

    monkeypatch.setattr(Path, "open", tracked_open)
    assert _sha256_file(payload) == expected
    assert read_sizes and max(read_sizes) == _HASH_CHUNK_SIZE


def test_env_parser_accepts_values_and_rejects_shell_syntax() -> None:
    assert parse_env(b"MCP_BIND=127.0.0.1\n# note\nMCP_PORT=8765\n") == {
        "MCP_BIND": "127.0.0.1",
        "MCP_PORT": "8765",
    }
    with pytest.raises(DeployError):
        parse_env(b"MCP_BIND=$(touch /tmp/no)\n")


def test_boot_guard_denies_interrupted_start_but_allows_deployer_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deploy import mcp_deploy

    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "operation-interrupted").write_text("interrupted\n")
    token = tmp_path / "start.pid"
    monkeypatch.setattr(mcp_deploy, "START_TOKEN", token)
    system = System(Paths(etc=etc, state=tmp_path / "state"))
    monkeypatch.setattr(system, "fsync_dir", lambda path: None)

    with pytest.raises(BootGuardDenied):
        boot_guard(system)

    nonce = "a" * 32
    token.write_text(f"{os.getpid()}:{mcp_deploy.time.time_ns()}:{nonce}\n")
    boot_guard(system)
    assert (system.p.state / f"boot-guard-{nonce}").is_file()

    token.write_text(f"{os.getpid()}:{mcp_deploy.time.time_ns() - 121_000_000_000}:{nonce}\n")
    with pytest.raises(BootGuardDenied):
        boot_guard(system)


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
    assert Paths(etc=tmp_path / "etc", state=tmp_path / "state").tls_root == tmp_path / "etc/tls"
    unit_template = (ROOT / "deploy/assemble-release.sh").read_text()
    assert "RestartPreventExitStatus=78" in unit_template
    assert "ExecStart=/usr/bin/python3 -I" in unit_template and "guarded-run" in unit_template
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


def test_bundle_accepts_sha256sum_binary_marker(tmp_path: Path) -> None:
    payload = tmp_path / "payload.whl"
    payload.write_bytes(b"wheel bytes")
    checksum = hashlib.sha256(payload.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{checksum} *payload.whl\n")
    assert verify_bundle(tmp_path)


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
        ["guarded-run"],
        ["preflight"],
        ["uninstall", "--yes"],
        [
            "configure-public-tls",
            "--bind",
            "10.11.1.30",
            "--allowed-sources",
            "10.11.1.0/24",
            "--cert",
            "origin.pem",
            "--key",
            "origin-key.pem",
        ],
    ):
        assert cli.parse_args(argv).command
    with pytest.raises(SystemExit):
        cli.parse_args(["configure"])
    with pytest.raises(SystemExit):
        cli.parse_args(["upgrade", "--bundle", "x", "--mistyped"])


def test_runbook_deployment_commands_parse_with_real_parsers() -> None:
    runbook = (ROOT / "docs/RUNBOOK.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```[^\n]*\n(.*?)```", runbook, flags=re.DOTALL)
    assert blocks
    deployment_commands = 0
    server_commands = 0
    helper_commands = 0
    for block in blocks:
        for line in block.splitlines():
            deploy_match = re.search(r"python3\s+-I\s+([^\s'\"]*mcp_deploy\.py)([^\n;&|]*)", line)
            if deploy_match:
                arguments = shlex.split(deploy_match.group(2).strip())
                parser().parse_args(arguments)
                deployment_commands += 1

            server_match = re.search(
                r"([^\s'\"]*/miautrix-itflow-mcp)\s+(new-token|check|run)(?:\s|$)",
                line,
            )
            if server_match:
                server_parser().parse_args([server_match.group(2)])
                server_commands += 1

            helper_match = re.search(
                r"database_helper\.py\s+(backup|restore|integrity|list)([^\n;&|]*)", line
            )
            if helper_match:
                arguments = [helper_match.group(1), *shlex.split(helper_match.group(2).strip())]
                database_helper_parser().parse_args(arguments)
                helper_commands += 1

    assert deployment_commands >= 10
    assert server_commands >= 1
    assert helper_commands == 3


def test_health_uses_public_host_for_tls_sni(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Paths(etc=tmp_path / "etc")
    paths.etc.mkdir()
    network = paths.etc / "network.env"
    network.write_text(
        "MCP_BIND=10.11.1.30\n"
        "MCP_PORT=8765\n"
        "MCP_ALLOWED_HOSTS=mcp-flow.miautrix.tech\n"
        "MCP_TLS_CERT_FILE=/etc/mcp/fullchain.pem\n"
    )
    system = System(paths)
    monkeypatch.setattr(system, "active", lambda: True)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        output = b"notAfter=Dec 12 00:00:00 2027 GMT\n" if "-enddate" in argv else b"ok"
        return subprocess.CompletedProcess(argv, 0, output, b"")

    monkeypatch.setattr(system, "run", fake_run)
    system.health(network)

    curl = [c for c in calls if c and c[0] == "curl"]
    assert len(curl) == 1
    assert "--resolve" in curl[0]
    assert "mcp-flow.miautrix.tech:8765:10.11.1.30" in curl[0]
    assert "--insecure" not in curl[0]
    assert "--cacert" in curl[0]
    assert curl[0][-1] == "https://mcp-flow.miautrix.tech:8765/healthz"


def test_service_check_uses_the_unit_environment(tmp_path: Path) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    paths.etc.mkdir()
    (paths.etc / "server.env").write_text(
        "ITFLOW_BASE_URL=https://192.0.2.123\nMCP_BIND=127.0.0.1\n"
    )
    (paths.etc / "network.env").write_text("MCP_PORT=8765\nMCP_BIND=127.0.0.2\n")
    system = System(paths)
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def record(argv: list[str], *, env: dict[str, str] | None = None) -> None:
        calls.append((argv, env))

    system.run = record  # type: ignore[method-assign]
    service_check(system)
    assert len(calls) == 1
    argv, environment = calls[0]
    assert argv[0:4] == ["runuser", "--preserve-environment", "-u", "miautrix-itflow-mcp"]
    assert environment is not None
    assert environment["ITFLOW_BASE_URL"] == "https://192.0.2.123"
    assert environment["MCP_BIND"] == "127.0.0.2"
    assert environment["MCP_PORT"] == "8765"
    assert environment["PATH"].startswith("/usr/local/sbin:")


def test_service_check_prints_local_confirmation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(etc=tmp_path / "etc", base=tmp_path / "opt")
    paths.etc.mkdir()
    (paths.etc / "server.env").write_text("ITFLOW_BASE_URL=https://example.invalid\n")
    (paths.etc / "network.env").write_text("MCP_BIND=127.0.0.1\nMCP_PORT=8765\n")
    system = System(paths)
    system.run = lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, b"", b"")  # type: ignore[method-assign]

    service_check(system)

    assert capsys.readouterr().out == "Configuración válida; no se contactó ITFlow.\n"


def test_backup_pruning_preserves_the_rollback_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
    )
    paths.deploy.mkdir()
    (paths.deploy / "rollback.json").write_text('{"backup":"database-schema-3.sqlite3"}')
    names = [f"database-{index:02}.sqlite3" for index in range(15)]
    names[14] = "database-schema-3.sqlite3"
    names.append("database-obsolete.sqlite3")
    deleted: list[str] = []

    def helper(
        _system: System,
        _release: Path,
        operation: str,
        _database: str,
        name: str | None = None,
        _digest: str | None = None,
    ) -> dict[str, object]:
        if operation == "backup":
            return {"name": "database-current.sqlite3"}
        if operation == "list":
            return {"backups": names}
        if operation == "delete":
            assert name is not None
            deleted.append(name)
            return {}
        raise AssertionError(operation)

    monkeypatch.setattr("deploy.mcp_deploy.database_helper", helper)
    result = backup(System(paths), tmp_path / "release")

    assert result["name"] == "database-current.sqlite3"
    assert "database-schema-3.sqlite3" not in deleted
    assert deleted == ["database-obsolete.sqlite3"]


@pytest.mark.skipif(os.name == "nt", reason="deployment symlinks are POSIX paths")
def test_status_reports_a_missing_rollback_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(
        base=tmp_path / "opt",
        etc=tmp_path / "etc",
        state=tmp_path / "state",
        deploy=tmp_path / "deploy",
        unit=tmp_path / "unit.service",
    )
    current = paths.base / "releases" / "release-0123456789abcdef"
    previous = paths.base / "releases" / "release-fedcba9876543210"
    current.mkdir(parents=True)
    previous.mkdir(parents=True)
    (paths.base / "current").symlink_to(current, target_is_directory=True)
    paths.etc.mkdir()
    paths.deploy.mkdir()
    (paths.deploy / "rollback.json").write_text(
        '{"backup":"database-schema-3.sqlite3","previous":"release-fedcba9876543210"}'
    )
    system = System(paths)
    monkeypatch.setattr(system, "active", lambda: False)
    system.run = lambda argv, **_kwargs: subprocess.CompletedProcess(  # type: ignore[method-assign]
        argv, 0, b"/unit.service\n", b""
    )
    monkeypatch.setattr(
        "deploy.mcp_deploy.database_helper", lambda *_args, **_kwargs: {"backups": []}
    )

    from deploy.mcp_deploy import status

    status(system)

    assert "rollback-target-backup=missing\n" in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="release scripts use POSIX shebangs")
def test_venv_console_scripts_use_the_stable_current_path(tmp_path: Path) -> None:
    paths = Paths(base=tmp_path / "opt")
    venv = tmp_path / "building/venv"
    scripts = venv / "bin"
    scripts.mkdir(parents=True)
    executable = scripts / "miautrix-itflow-mcp"
    executable.write_text(f"#!{venv}/bin/python\nprint('ok')\n")
    executable.chmod(0o755)

    System(paths).stabilize_venv_scripts(venv)

    assert executable.read_text().startswith(f"#!{paths.base}/current/venv/bin/python\n")
    assert executable.stat().st_mode & 0o777 == 0o755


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
