#!/usr/bin/env python3
"""Verify an upgrade drains its service before asking SQLite for a backup."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def load_deployer(path: Path) -> ModuleType:
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("mcp_deploy_under_test", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load deployment program.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    deployer_path = Path(sys.argv[1])
    bundle = Path(sys.argv[2])
    deployer = load_deployer(deployer_path)
    original_backup = deployer.backup
    backups = 0

    def backup_after_stop(system: Any, release: Path | None = None) -> dict[str, object]:
        nonlocal backups
        state = subprocess.run(
            ["/usr/bin/systemctl", "is-active", "miautrix-itflow-mcp.service"],
            check=False,
            capture_output=True,
            text=True,
        )
        if state.returncode == 0:
            raise AssertionError("Upgrade began its database backup while the service was active.")
        backups += 1
        return original_backup(system, release)

    deployer.backup = backup_after_stop
    result = deployer.main(["upgrade", "--bundle", str(bundle)])
    if result != 1 or backups != 1:
        raise AssertionError(
            f"Expected one stopped-service backup and a failed upgrade, got {result}."
        )
    print(  # noqa: T201 -- live-test progress is part of the captured test evidence.
        "PASS failed upgrade took its recovery backup after stopping the old service"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
