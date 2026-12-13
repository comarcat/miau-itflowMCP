from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is required to exercise the static panel script")
def test_panel_ui_token_identity_settings_and_audit_flows() -> None:
    result = subprocess.run(  # noqa: S603 -- runs the fixed checked-in UI harness.
        [NODE, str(ROOT / "tests/panel/panel_ui_harness.cjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "panel UI flows passed"
