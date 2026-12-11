from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SCRIPTS = [
    DEPLOY / name for name in ("install.sh", "upgrade.sh", "rollback.sh", "assemble-release.sh")
]


def _bash_or_skip() -> str:
    if os.name == "nt":
        pytest.skip("deployment harness runs in Linux/WSL; Windows does not run deployment scripts")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is unavailable")
    if os.geteuid() == 0:
        pytest.skip("deployment harness must run as an unprivileged user")
    return bash


def _run(
    bash: str, script: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603
        [bash, str(script), *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
    )


def test_deploy_sources_and_attributes_use_lf() -> None:
    attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "deploy/** text eol=lf" in attrs
    for path in DEPLOY.iterdir():
        if path.is_file():
            assert b"\r\n" not in path.read_bytes(), path.name


def test_unit_has_lxc_safe_limits_and_no_ip_egress_deny() -> None:
    unit = (DEPLOY / "miautrix-itflow-mcp.service").read_text(encoding="utf-8")
    assert "TimeoutStopSec=45" in unit
    assert "StartLimitIntervalSec=" in unit and "StartLimitBurst=" in unit
    assert "CapabilityBoundingSet=" in unit and "RestrictAddressFamilies=" in unit
    assert "IPAddressDeny=" not in unit and "IPAddressAllow=" not in unit


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_scripts_reject_unknown_arguments_in_any_order(script: Path) -> None:
    bash = _bash_or_skip()
    result = _run(bash, script, "--dry-run", "--typo")
    assert result.returncode != 0
    assert b"Unknown argument" in result.stderr


def test_install_dry_run_uses_temporary_root_without_changes(tmp_path: Path) -> None:
    bash = _bash_or_skip()
    prefix = tmp_path / "root"
    prefix.mkdir()
    flow = tmp_path / "itflow"
    (flow / "uploads").mkdir(parents=True)
    (flow / "config.php").write_text("<?php // fake\n", encoding="utf-8")
    socket_dir = tmp_path / "mysqld"
    socket_dir.mkdir()
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    script = bundle / "install.sh"
    shutil.copy2(DEPLOY / "install.sh", script)
    (bundle / "requirements.txt").write_text("", encoding="utf-8")
    (bundle / "TARGET").write_text("python=3.13\narchitecture=x86_64\n", encoding="utf-8")
    import hashlib

    checksums = []
    for name in ("requirements.txt", "TARGET"):
        digest = hashlib.sha256((bundle / name).read_bytes()).hexdigest()
        checksums.append(f"{digest}  {name}")
    (bundle / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for command in ("sqlite3", "curl", "systemctl", "systemd-analyze", "runuser", "systemd-run"):
        stub = stubs / command
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)
    before = sorted(str(path.relative_to(prefix)) for path in prefix.rglob("*"))
    env = os.environ | {"MIAUTRIX_TEST_MODE": "1", "PATH": f"{stubs}:{os.environ['PATH']}"}
    result = _run(
        bash,
        script,
        "--dry-run",
        "--root-prefix",
        str(prefix),
        "--itflow-root",
        str(flow),
        "--itflow-config",
        str(flow / "config.php"),
        "--itflow-uploads",
        str(flow / "uploads"),
        "--mariadb-dir",
        str(socket_dir),
        env=env,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert b"DRY RUN: no files" in result.stdout
    assert sorted(str(path.relative_to(prefix)) for path in prefix.rglob("*")) == before


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_scripts_pass_bash_parser(script: Path) -> None:
    bash = _bash_or_skip()
    result = subprocess.run([bash, "-n", str(script)], capture_output=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr.decode(errors="replace")
