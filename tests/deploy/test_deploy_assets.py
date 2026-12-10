from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = sorted((ROOT / "deploy").glob("*.sh"))


def _bash_or_skip() -> str:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is unavailable; install WSL or Git Bash outside this test run")
    probe = subprocess.run([bash, "-c", "set -o pipefail"], capture_output=True, check=False)  # noqa: S603
    if probe.returncode != 0:
        pytest.skip("bash is present as a launcher but no working shell is configured")
    return bash


def test_deploy_files_have_lf_line_endings() -> None:
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "deploy/** text eol=lf" in attributes
    for path in (ROOT / "deploy").rglob("*"):
        if not path.is_file():
            continue
        contents = path.read_bytes()
        assert b"\r\n" not in contents, path.name


def test_unit_does_not_block_egress_and_limits_restart_loops() -> None:
    unit = (ROOT / "deploy" / "miautrix-itflow-mcp.service").read_text(encoding="utf-8")
    assert "IPAddressDeny=any" not in unit
    assert "StartLimitIntervalSec=" in unit
    assert "StartLimitBurst=" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "InaccessiblePaths=" not in unit


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_scripts_pass_bash_syntax_if_bash_is_available(script: Path) -> None:
    bash = _bash_or_skip()
    completed = subprocess.run(  # noqa: S603
        [bash, "-n"],
        input=script.read_bytes(),
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_unknown_argument_is_rejected_before_work(script: Path, tmp_path: Path) -> None:
    bash = _bash_or_skip()
    completed = subprocess.run(  # noqa: S603
        [bash, "-s", "--", "--dry-run", "--typo"],
        cwd=tmp_path,
        input=script.read_bytes(),
        capture_output=True,
        check=False,
    )
    assert completed.returncode != 0
    assert b"Unknown argument" in completed.stderr
    assert list(tmp_path.iterdir()) == []


def test_installer_dry_run_contract_is_explicit() -> None:
    source = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert (
        "DRY RUN: no files, users, directories, services or permissions will be changed." in source
    )
    assert "eval" not in source
    upgrade = (ROOT / "deploy" / "upgrade.sh").read_text(encoding="utf-8")
    rollback = (ROOT / "deploy" / "rollback.sh").read_text(encoding="utf-8")
    assert "DRY RUN: no changes were made" in upgrade
    assert "DRY RUN: no service, release or database changes were made." in rollback


def test_all_scripts_reject_unknown_flags_and_rollback_checks_release_containment() -> None:
    for script in SCRIPTS:
        source = script.read_text(encoding="utf-8")
        assert "Unknown argument" in source, script.name
        assert re.search(r"(?:^|\s)eval(?:\s|$)", source) is None, script.name
    rollback = (ROOT / "deploy" / "rollback.sh").read_text(encoding="utf-8")
    assert "TARGET_PATH" in rollback
    assert '"$BASE"/releases/*' in rollback


def test_bundle_uses_hash_pinned_offline_wheels_and_platform_manifest() -> None:
    assembler = (ROOT / "deploy" / "assemble-release.sh").read_text(encoding="utf-8")
    installer = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    upgrade = (ROOT / "deploy" / "upgrade.sh").read_text(encoding="utf-8")
    assert "pip download" in assembler
    assert "--require-hashes --only-binary=:all: --no-deps" in assembler
    assert (
        "--python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none" in assembler
    )
    assert "wheelhouse/*.whl" in assembler
    assert '--no-index --find-links "$ROOT/deploy/wheelhouse" --require-hashes' in installer
    assert '--no-index --find-links "$ROOT/deploy/wheelhouse" --require-hashes' in upgrade
    assert '"$(uname -m)" == "$TARGET_ARCH"' in installer
    assert '"$(uname -m)" == "$TARGET_ARCH"' in upgrade
