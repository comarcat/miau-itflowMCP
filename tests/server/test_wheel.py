from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _uv_env() -> dict[str, str]:
    env = os.environ.copy()
    env["UV_LINK_MODE"] = "copy"
    return env


def test_built_wheel_console_script_runs_in_clean_environment(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None, "uv is required for the packaging acceptance test"
    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    build = subprocess.run(
        [uv, "build", "--out-dir", str(output_dir)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=_uv_env(),
    )
    assert build.returncode == 0, build.stderr
    wheels = list(output_dir.glob("*.whl"))
    assert len(wheels) == 1

    clean_env = tmp_path / "venv"
    create_env = subprocess.run(
        [uv, "venv", "--python", sys.executable, str(clean_env)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=_uv_env(),
    )
    assert create_env.returncode == 0, create_env.stderr
    python = clean_env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    install = subprocess.run(
        [uv, "pip", "install", "--python", str(python), str(wheels[0])],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=_uv_env(),
    )
    assert install.returncode == 0, install.stderr
    executable = clean_env / (
        "Scripts/miautrix-itflow-mcp.exe" if sys.platform == "win32" else "bin/miautrix-itflow-mcp"
    )
    help_result = subprocess.run(
        [str(executable), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "new-token" in help_result.stdout
