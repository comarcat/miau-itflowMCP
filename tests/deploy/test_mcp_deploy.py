from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import signal
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ALLOWED_FILE_IO_FUNCTIONS: set[str] = set()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from deploy.database_helper import _parser as _database_helper_parser  # noqa: E402
from deploy.mcp_deploy import (  # noqa: E402
    Action,
    DeployError,
    Paths,
    Result,
    Runner,
    System,
    _actions_for_install,
    _configure,
    _file_action,
    _parser,
    _prune,
    _rollback_actions,
    _upgrade_actions,
    main,
)


class FakeSystem(System):
    """Filesystem-backed system double with deterministic command and failure states."""

    def __init__(self, paths: Paths) -> None:
        super().__init__(paths)
        self.calls: list[tuple[str, ...]] = []
        self.units_loaded = False
        self.active = False
        self.fail_command: str | None = None
        self.fail_after_mutation = False
        self.undo_fail = False
        self.user_present = False
        self.fail_action_at: int | None = None
        self.fail_mid_action_at: int | None = None
        self.fail_after_action_at: int | None = None
        self.power_cut_after_action_at: int | None = None
        self.owners: dict[str, tuple[str, str]] = {}
        self.database_users: list[str] = []

    def before_action(self, index: int) -> None:
        if self.fail_action_at == index:
            raise DeployError("Injected before-action failure.")

    def after_action(self, index: int) -> None:
        if self.power_cut_after_action_at == index:
            raise SystemExit("Injected power cut.")
        if self.fail_mid_action_at == index:
            raise DeployError("Injected mid-action failure.")

    def after_checkpoint(self, index: int) -> None:
        if self.fail_after_action_at == index:
            raise DeployError("Injected after-action failure.")

    def chown(self, path: Path, user: str, group: str) -> None:
        self.owners[str(path)] = (user, group)

    def chmod(self, path: Path, mode: int) -> None:
        if self.paths.resolve(path).exists():
            super().chmod(path, mode)

    def user_exists(self, username: str) -> bool:
        return username == "root" or (username == "miautrix-itflow-mcp" and self.user_present)

    def symlink_swap(self, link: Path, target: Path) -> None:
        marker = b"FAKE-SYMLINK:" + str(target).encode("utf-8")
        self.write_atomic(link, marker, 0o600)

    def run(
        self,
        argv: Sequence[str],
        *,
        input_text: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        del input_text, env
        self.calls.append(tuple(argv))
        command = Path(argv[0]).name
        if command == "runuser":
            self.database_users.append(str(argv[2]))
            # run_database_helper places the operation after the helper path and before --state-dir.
            marker = argv.index("--state-dir")
            operation = argv[marker - 1]
            state = Path(argv[marker + 1])
            backups = state / "backups"
            database = Path(argv[argv.index("--database") + 1]) if "--database" in argv else None
            name = argv[argv.index("--name") + 1] if "--name" in argv else None
            digest = argv[argv.index("--sha256") + 1] if "--sha256" in argv else None
            if operation == "init":
                backups.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif operation == "remove-empty":
                if backups.exists():
                    backups.rmdir()
            elif operation == "list":
                names = (
                    sorted(path.name for path in backups.glob("*.sqlite3"))
                    if backups.exists()
                    else []
                )
                return Result(0, stdout=json.dumps({"backups": names}))
            elif operation == "schema":
                if database is None or not database.exists():
                    return Result(0, stdout='{"schema": null}')
                with sqlite3.connect(database) as connection:
                    schema = connection.execute("PRAGMA user_version").fetchone()[0]
                return Result(0, stdout=json.dumps({"schema": schema}))
            elif operation == "backup":
                assert database is not None and name is not None
                if not database.exists():
                    return Result(0, stdout='{"missing": true}')
                backups.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = backups / name
                with (
                    contextlib.closing(sqlite3.connect(database)) as source,
                    contextlib.closing(sqlite3.connect(target)) as dest,
                ):
                    source.backup(dest)
                content_hash = hashlib.sha256(target.read_bytes()).hexdigest()
                with sqlite3.connect(database) as connection:
                    schema = connection.execute("PRAGMA user_version").fetchone()[0]
                return Result(
                    0,
                    stdout=json.dumps(
                        {"missing": False, "name": name, "schema": schema, "sha256": content_hash}
                    ),
                )
            elif operation == "restore":
                assert database is not None and name is not None and digest is not None
                target = backups / name
                if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    return Result(1, stderr="checksum mismatch")
                database.parent.mkdir(parents=True, exist_ok=True)
                with (
                    contextlib.closing(sqlite3.connect(target)) as source,
                    contextlib.closing(sqlite3.connect(database)) as dest,
                ):
                    source.backup(dest)
            elif operation == "delete":
                assert name is not None
                (backups / name).unlink(missing_ok=True)
            else:
                return Result(1, stderr="unknown database helper operation")
            return Result(0, stdout="{}")
        if command == self.fail_command:
            if self.fail_after_mutation and command == "systemctl" and "start" in argv:
                self.active = True
            return Result(1, stderr="injected command failure")
        if command == "ip":
            return Result(0, stdout="2: eth0 inet 10.11.1.5/24 scope global eth0\n")
        if command == "ss":
            return Result(0)
        if command == "openssl":
            if "basicConstraints" in argv:
                return Result(0, stdout="X509v3 Basic Constraints: critical\n    CA:TRUE\n")
            if "-pubkey" in argv or "-pubout" in argv:
                return Result(0, stdout="fake-public-key\n")
            return Result(0)
        if command == "systemctl":
            if "daemon-reload" in argv:
                self.units_loaded = self.paths.resolve(self.paths.unit).is_file()
            elif "stop" in argv:
                self.active = False
            elif "start" in argv or "restart" in argv:
                if not self.units_loaded or self.fail_after_mutation:
                    return Result(1, stderr="unit failed to start")
                self.active = True
            elif "is-active" in argv:
                return Result(0 if self.active else 3)
        elif command == "getent":
            return Result(0 if self.user_present or argv[-1] == "root" else 2)
        elif command == "useradd":
            self.user_present = True
        elif command == "userdel":
            self.user_present = False
        elif command == "python3" and len(argv) >= 4 and argv[1:3] == ["-m", "venv"]:
            venv = Path(argv[3])
            (venv / "bin").mkdir(parents=True, exist_ok=True)
            (venv / "bin/pip").write_text("#!/bin/sh\n", encoding="utf-8")
        elif command == "pip" and "install" in argv:
            executable = Path(argv[0]).parent / "miautrix-itflow-mcp"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o755)
        return Result(0)

    def write_atomic(self, path: Path, data: bytes, mode: int = 0o644) -> None:
        super().write_atomic(path, data, mode)
        if self.fail_after_mutation:
            self.fail_after_mutation = False
            raise DeployError("Injected after-write failure.")


def _bundle(root: Path) -> Path:
    bundle = root / "bundle"
    (bundle / "wheelhouse").mkdir(parents=True)
    files = {
        "app-1.0.0-py3-none-any.whl": b"fake wheel",
        "TARGET": b"python=3.13\narchitecture=x86_64\n",
        "requirements.txt": b"",
        "server.env.example": b"ITFLOW_BASE_URL=https://itflow.example\nITFLOW_API_KEY_FILE=/etc/miautrix-itflow-mcp/itflow-api-key\nMCP_IDENTITIES_FILE=/etc/miautrix-itflow-mcp/identities.toml\nMCP_ALLOWED_CLIENT_IDS=0\nMCP_DB_PATH=/var/lib/miautrix-itflow-mcp/state.sqlite3\nMCP_TRANSPORT=http\nMCP_READ_ONLY=true\n",
        "database_helper.py": (ROOT / "deploy/database_helper.py").read_bytes(),
    }
    hashes: list[str] = []
    for name, data in files.items():
        (bundle / name).write_bytes(data)
        hashes.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (bundle / "SHA256SUMS").write_text("\n".join(hashes) + "\n", encoding="utf-8")
    return bundle


def _application_parser() -> argparse.ArgumentParser:
    source = (ROOT / "src/miautrix_itflow_mcp/__main__.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    parser_function = next(
        node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "_parser"
    )
    extracted = ast.Module(body=[parser_function], type_ignores=[])
    namespace: dict[str, object] = {"argparse": argparse}
    exec(compile(extracted, "src/miautrix_itflow_mcp/__main__.py", "exec"), namespace)  # noqa: S102 -- execute only the parser function extracted from local source
    return namespace["_parser"]()  # type: ignore[operator, no-any-return]


def _tree(root: Path) -> dict[str, tuple[str, int, bytes | str | None]]:
    result: dict[str, tuple[str, int, bytes | str | None]] = {}
    if not root.exists():
        return result
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", 0, os.readlink(path))
        elif path.is_file():
            if path.suffix == ".sqlite3":
                with sqlite3.connect(path) as connection:
                    database_state = {
                        "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
                        "dump": list(connection.iterdump()),
                    }
                result[relative] = (
                    "database",
                    path.stat().st_mode & 0o777,
                    json.dumps(database_state, sort_keys=True),
                )
            else:
                result[relative] = ("file", path.stat().st_mode & 0o777, path.read_bytes())
        else:
            result[relative] = ("directory", path.stat().st_mode & 0o777, None)
    return result


def _configure_plan(
    fake: FakeSystem,
    input_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    bind: str | None = None,
    lan: bool = False,
) -> list[Action]:
    paths = [input_dir / "config.php", input_dir / "uploads", input_dir / "mysqld"]
    input_dir.mkdir(parents=True, exist_ok=True)
    paths[0].write_text("fake config", encoding="utf-8")
    paths[1].mkdir()
    paths[2].mkdir()
    arguments = [
        "--dry-run",
        "configure",
        "--config",
        str(paths[0]),
        "--uploads",
        str(paths[1]),
        "--mariadb-dir",
        str(paths[2]),
    ]
    if bind:
        arguments.extend(["--bind", bind])
    if lan:
        for filename in ("server.crt", "server.key", "ca.pem"):
            (input_dir / filename).write_bytes(b"fake TLS material")
        arguments.extend(
            [
                "--allowed-sources",
                "10.11.1.0/24",
                "--cert",
                str(input_dir / "server.crt"),
                "--key",
                str(input_dir / "server.key"),
                "--ca",
                str(input_dir / "ca.pem"),
            ]
        )
    args = _parser().parse_args(arguments)
    captured: list[Action] = []

    def capture_plan(
        self: Runner,
        operation: str,
        actions: list[Action],
        *,
        dry_run: bool = False,
        release: str = "",
    ) -> None:
        del self
        del release
        assert operation == "configure" and dry_run
        captured.extend(actions)

    original = Runner.execute
    monkeypatch.setattr(Runner, "execute", capture_plan)
    try:
        _configure(fake, args)
    finally:
        monkeypatch.setattr(Runner, "execute", original)
    return captured


@pytest.mark.parametrize("failure_kind", ["before", "middle", "after"])
def test_every_fresh_install_action_rolls_back(failure_kind: str, tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    initial_root = tmp_path / "system"
    paths = Paths(root=initial_root)
    initial_root.mkdir()
    for existing in (
        "etc/systemd/system",
        "opt",
        "usr/local/lib",
        "usr/local/sbin",
        "var/lib",
    ):
        (initial_root / existing).mkdir(parents=True)
    planner_system = FakeSystem(paths)
    actions = _actions_for_install(planner_system, bundle, "test-release")
    initial = _tree(initial_root)
    assert actions
    for action_index in range(len(actions)):
        case_root = tmp_path / f"case-{action_index}"
        shutil.copytree(initial_root, case_root)
        fake = FakeSystem(Paths(root=case_root))
        failure_actions = _actions_for_install(fake, bundle, "test-release")
        if failure_kind == "before":
            fake.fail_action_at = action_index
        elif failure_kind == "middle":
            fake.fail_mid_action_at = action_index
        else:
            fake.fail_after_action_at = action_index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "interrupted.json").execute(
                "install", failure_actions
            )
        assert _tree(case_root) == initial, (
            failure_kind,
            action_index,
            failure_actions[action_index].name,
            str(failure.value),
        )
        assert fake.owners == {}
        assert not fake.user_present
        assert not fake.active
        assert not fake.units_loaded
        assert all(user == "miautrix-itflow-mcp" for user in fake.database_users)


@pytest.mark.parametrize("was_active", [False, True])
@pytest.mark.parametrize("failure_kind", ["before", "middle", "after"])
def test_every_upgrade_action_rolls_back(
    was_active: bool, failure_kind: str, tmp_path: Path
) -> None:
    bundle = _bundle(tmp_path)
    initial_root = tmp_path / "upgrade-system"
    paths = Paths(root=initial_root)
    for existing in (
        "etc/systemd/system/miautrix-itflow-mcp.service.d",
        "opt/miautrix-itflow-mcp/releases/previous",
        "var/lib/miautrix-itflow-mcp",
        "var/lib/miautrix-itflow-mcp-deploy/backups",
        "var/lib/miautrix-itflow-mcp-deploy/releases",
    ):
        (initial_root / existing).mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    database = paths.resolve(paths.state / "state.sqlite3")
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA user_version=1")
    (paths.resolve(paths.unit)).write_text("old unit", encoding="utf-8")
    (paths.resolve(paths.dropin)).write_text("old dropin", encoding="utf-8")
    initial = _tree(initial_root)
    planner = FakeSystem(paths)
    planner.units_loaded = True
    planner.active = was_active
    actions = _upgrade_actions(
        planner,
        bundle,
        "next-release",
        paths.base / "releases/previous",
        paths.base / "releases/next-release",
        paths.state / "state.sqlite3",
        "next-release.sqlite3",
        1,
        was_active,
        {},
    )
    for index in range(len(actions)):
        case_root = tmp_path / f"upgrade-{was_active}-{failure_kind}-{index}"
        shutil.copytree(initial_root, case_root)
        fake = FakeSystem(Paths(root=case_root))
        fake.units_loaded = True
        fake.active = was_active
        case_actions = _upgrade_actions(
            fake,
            bundle,
            "next-release",
            fake.paths.base / "releases/previous",
            fake.paths.base / "releases/next-release",
            fake.paths.state / "state.sqlite3",
            "next-release.sqlite3",
            1,
            was_active,
            {},
        )
        if failure_kind == "before":
            fake.fail_action_at = index
        elif failure_kind == "middle":
            fake.fail_mid_action_at = index
        else:
            fake.fail_after_action_at = index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "interrupted.json").execute("upgrade", case_actions)
        assert _tree(case_root) == initial, (
            was_active,
            failure_kind,
            index,
            case_actions[index].name,
            str(failure.value),
        )
        assert fake.active is was_active and fake.units_loaded
        assert all(user == "miautrix-itflow-mcp" for user in fake.database_users)


@pytest.mark.parametrize("failure_kind", ["before", "middle", "after"])
def test_every_loopback_configure_action_rolls_back(
    failure_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial_root = tmp_path / "configure-system"
    paths = Paths(root=initial_root)
    (initial_root / "var/lib/miautrix-itflow-mcp-deploy").mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    paths.resolve(paths.unit).parent.mkdir(parents=True, exist_ok=True)
    paths.resolve(paths.unit).write_text("unit", encoding="utf-8")
    (initial_root / "etc/systemd/system/miautrix-itflow-mcp.service.d").mkdir(parents=True)
    initial = _tree(initial_root)
    planner = FakeSystem(paths)
    planner.units_loaded = True
    actions = _configure_plan(planner, tmp_path / "inputs-plan", monkeypatch)
    assert actions
    for index in range(len(actions)):
        case_root = tmp_path / f"configure-{failure_kind}-{index}"
        shutil.copytree(initial_root, case_root)
        fake = FakeSystem(Paths(root=case_root))
        fake.units_loaded = True
        case_actions = _configure_plan(
            fake, tmp_path / f"inputs-{failure_kind}-{index}", monkeypatch
        )
        if failure_kind == "before":
            fake.fail_action_at = index
        elif failure_kind == "middle":
            fake.fail_mid_action_at = index
        else:
            fake.fail_after_action_at = index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "interrupted.json").execute(
                "configure", case_actions
            )
        assert _tree(case_root) == initial, (
            failure_kind,
            index,
            case_actions[index].name,
            str(failure.value),
        )
        assert not fake.active and fake.units_loaded and fake.owners == {}


@pytest.mark.parametrize("scenario", ["loopback_to_lan", "lan_to_loopback", "rotate_certificate"])
@pytest.mark.parametrize("failure_kind", ["before", "middle", "after"])
def test_configure_mode_transitions_and_tls_rotation_are_transactional(
    scenario: str, failure_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "configure-transition-system"
    paths = Paths(root=root)
    for relative in (
        "etc/systemd/system/miautrix-itflow-mcp.service.d",
        "var/lib/miautrix-itflow-mcp-deploy",
    ):
        (root / relative).mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    unit = paths.resolve(paths.unit)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("unit", encoding="utf-8")
    tls_key = paths.etc / "tls/server.key"
    initial_owners: dict[str, tuple[str, str]] = {}
    if scenario in {"lan_to_loopback", "rotate_certificate"}:
        tls_dir = paths.resolve(paths.etc / "tls")
        tls_dir.mkdir(parents=True)
        for filename, data in (
            ("server.crt", b"old certificate"),
            ("server.key", b"old key"),
            ("client-ca.pem", b"old CA"),
        ):
            (tls_dir / filename).write_bytes(data)
        paths.resolve(paths.etc / "deploy.env").write_text(
            "MCP_BIND=10.11.1.5\nMCP_ALLOWED_SOURCES=10.11.1.0/24\n",
            encoding="utf-8",
        )
        paths.resolve(paths.dropin).write_text("old isolation", encoding="utf-8")
        initial_owners[str(tls_key)] = ("miautrix-itflow-mcp", "miautrix-itflow-mcp")
    initial = _tree(root)
    bind = "127.0.0.1" if scenario == "lan_to_loopback" else "10.11.1.5"
    use_tls = scenario != "lan_to_loopback"
    was_active = scenario == "rotate_certificate"
    planner = FakeSystem(paths)
    planner.units_loaded = True
    planner.active = was_active
    planner.owners = dict(initial_owners)
    actions = _configure_plan(
        planner,
        tmp_path / f"transition-inputs-{scenario}-plan",
        monkeypatch,
        bind=bind,
        lan=use_tls,
    )
    assert actions
    for index in range(len(actions)):
        case_root = tmp_path / f"transition-{scenario}-{failure_kind}-{index}"
        shutil.copytree(root, case_root)
        fake = FakeSystem(Paths(root=case_root))
        fake.units_loaded = True
        fake.active = was_active
        fake.owners = dict(initial_owners)
        case_actions = _configure_plan(
            fake,
            tmp_path / f"transition-inputs-{scenario}-{failure_kind}-{index}",
            monkeypatch,
            bind=bind,
            lan=use_tls,
        )
        if failure_kind == "before":
            fake.fail_action_at = index
        elif failure_kind == "middle":
            fake.fail_mid_action_at = index
        else:
            fake.fail_after_action_at = index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "interrupted.json").execute(
                "configure", case_actions
            )
        assert _tree(case_root) == initial, (
            scenario,
            failure_kind,
            index,
            case_actions[index].name,
            str(failure.value),
        )
        assert fake.active is was_active and fake.units_loaded and fake.owners == initial_owners


@pytest.mark.parametrize("schema_changed", [False, True])
@pytest.mark.parametrize("was_active", [False, True])
@pytest.mark.parametrize("failure_kind", ["before", "middle", "after"])
def test_every_rollback_action_restores_full_state(
    schema_changed: bool, was_active: bool, failure_kind: str, tmp_path: Path
) -> None:
    initial_root = tmp_path / "rollback-system"
    paths = Paths(root=initial_root)
    previous = paths.base / "releases/previous"
    current = paths.base / "releases/current"
    for relative in (
        "etc/systemd/system/miautrix-itflow-mcp.service.d",
        "var/lib/miautrix-itflow-mcp/backups",
        "var/lib/miautrix-itflow-mcp-deploy/backups",
    ):
        (initial_root / relative).mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    paths.resolve(previous).mkdir(parents=True)
    paths.resolve(current).mkdir()
    paths.resolve(paths.base / "current").write_bytes(
        b"FAKE-SYMLINK:/opt/miautrix-itflow-mcp/releases/current"
    )
    database = paths.resolve(paths.state / "state.sqlite3")
    backup = paths.resolve(paths.state / "backups/previous.sqlite3")
    for database_path, schema_version, row_value in (
        (database, 2 if schema_changed else 1, "after"),
        (backup, 1, "before"),
    ):
        with sqlite3.connect(database_path) as connection:
            connection.execute("CREATE TABLE audit (value TEXT)")
            connection.execute("INSERT INTO audit VALUES (?)", (row_value,))
            connection.execute(f"PRAGMA user_version={schema_version}")
    unit = paths.resolve(paths.unit)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("unit", encoding="utf-8")
    initial = _tree(initial_root)
    backup_hash = hashlib.sha256(backup.read_bytes()).hexdigest()
    planner = FakeSystem(paths)
    planner.units_loaded = True
    planner.active = was_active
    actions = _rollback_actions(
        planner,
        current,
        previous,
        database,
        "previous.sqlite3",
        backup_hash,
        "before-rollback.sqlite3",
        schema_changed,
        was_active,
    )
    assert actions
    for index in range(len(actions)):
        case_root = tmp_path / f"rollback-{schema_changed}-{was_active}-{failure_kind}-{index}"
        shutil.copytree(initial_root, case_root)
        fake_paths = Paths(root=case_root)
        fake = FakeSystem(fake_paths)
        fake.units_loaded = True
        fake.active = was_active
        case_actions = _rollback_actions(
            fake,
            fake_paths.base / "releases/current",
            fake_paths.base / "releases/previous",
            fake_paths.resolve(fake_paths.state / "state.sqlite3"),
            "previous.sqlite3",
            backup_hash,
            "before-rollback.sqlite3",
            schema_changed,
            was_active,
        )
        if failure_kind == "before":
            fake.fail_action_at = index
        elif failure_kind == "middle":
            fake.fail_mid_action_at = index
        else:
            fake.fail_after_action_at = index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "interrupted.json").execute("rollback", case_actions)
        assert _tree(case_root) == initial, (
            schema_changed,
            was_active,
            failure_kind,
            index,
            case_actions[index].name,
            str(failure.value),
        )
        assert fake.active is was_active and fake.units_loaded and fake.owners == {}


def test_runner_continues_undo_after_one_undo_fails(tmp_path: Path) -> None:
    paths = Paths(root=tmp_path / "system")
    paths.root.mkdir()
    (paths.root / "var/lib").mkdir(parents=True)
    fake = FakeSystem(paths)
    events: list[str] = []
    actions = [
        Action(
            "one",
            lambda: events.append("apply-one"),
            lambda: events.append("undo-one"),
        ),
        Action(
            "two",
            lambda: events.append("apply-two"),
            lambda: (_ for _ in ()).throw(RuntimeError("bad undo")),
        ),
        Action(
            "three",
            lambda: (_ for _ in ()).throw(RuntimeError("action failed")),
            lambda: events.append("undo-three"),
        ),
    ]
    with pytest.raises(DeployError):
        Runner(fake, paths.metadata / "interrupted.json").execute("configure", actions)
    assert events[-2:] == ["undo-three", "undo-one"]


def test_power_cut_keeps_simple_interrupted_marker(tmp_path: Path) -> None:
    root = tmp_path / "powercut"
    paths = Paths(root=root)
    (root / "etc").mkdir(parents=True)
    (root / "var/lib/miautrix-itflow-mcp-deploy").mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    config = paths.etc / "deploy.env"
    paths.resolve(config).parent.mkdir(parents=True)
    paths.resolve(config).write_text("MCP_BIND=127.0.0.1\n", encoding="utf-8")
    initial = _tree(root)
    fake = FakeSystem(paths)
    fake.power_cut_after_action_at = 0
    actions = [
        _file_action(fake, config, b"MCP_BIND=10.1.2.3\n", 0o640),
        Action(
            "later action",
            lambda: None,
            lambda: None,
        ),
    ]
    with pytest.raises(SystemExit, match="Injected power cut"):
        Runner(fake, paths.metadata / "interrupted.json").execute(
            "configure", actions, release="test-release"
        )
    marker = paths.resolve(paths.metadata / "interrupted.json")
    assert marker.is_file()
    marker_value = json.loads(marker.read_text(encoding="utf-8"))
    assert marker_value["operation"] == "configure"
    assert marker_value["release"] == "test-release"
    assert isinstance(marker_value["time"], float)
    assert _tree(root) != initial


def test_clear_interrupted_only_removes_marker(tmp_path: Path) -> None:
    root = tmp_path / "clear-marker"
    paths = Paths(root=root)
    (root / "var/lib/miautrix-itflow-mcp-deploy").mkdir(parents=True)
    paths.resolve(paths.metadata / "interrupted.json").write_text(
        '{"operation":"upgrade","release":"next","time":1}', encoding="utf-8"
    )
    sentinel = paths.resolve(paths.metadata / "keep.txt")
    sentinel.write_text("keep", encoding="utf-8")
    fake = FakeSystem(paths)
    assert main(["clear-interrupted"], system=fake) == 0
    assert not paths.resolve(paths.metadata / "interrupted.json").exists()
    assert sentinel.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize(
    "arguments",
    [
        ["install", "--bundle", "missing"],
        ["configure", "--config", "/itflow/config.php", "--uploads", "/itflow/uploads"],
        ["upgrade", "--bundle", "missing"],
        ["rollback"],
    ],
)
def test_mutating_operations_refuse_interrupted_marker(
    arguments: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = Paths(root=tmp_path / "refuse-interrupted")
    paths.root.mkdir()
    paths.resolve(paths.metadata).mkdir(parents=True)
    marker = paths.resolve(paths.metadata / "interrupted.json")
    marker.write_text('{"operation":"upgrade","release":"next","time":1}', encoding="utf-8")
    fake = FakeSystem(paths)

    assert main(arguments, system=fake) == 1
    assert "restore the LXC snapshot" in capsys.readouterr().err
    assert marker.is_file()


def test_dry_run_clear_interrupted_does_not_remove_marker(tmp_path: Path) -> None:
    paths = Paths(root=tmp_path / "dry-clear")
    paths.resolve(paths.metadata).mkdir(parents=True)
    marker = paths.resolve(paths.metadata / "interrupted.json")
    marker.write_text("{}", encoding="utf-8")

    assert main(["--dry-run", "clear-interrupted"], system=FakeSystem(paths)) == 0
    assert marker.is_file()


def test_prune_keeps_current_previous_and_deletes_backup_as_service_user(
    tmp_path: Path,
) -> None:
    paths = Paths(root=tmp_path / "prune")
    releases = paths.resolve(paths.base / "releases")
    releases.mkdir(parents=True)
    (paths.resolve(paths.metadata / "releases")).mkdir(parents=True)
    (paths.resolve(paths.state / "backups")).mkdir(parents=True)
    for name in ("current", "previous", "recent", "old"):
        release = releases / name
        release.mkdir()
    paths.resolve(paths.base / "current").write_bytes(
        b"FAKE-SYMLINK:/opt/miautrix-itflow-mcp/releases/current"
    )
    (paths.resolve(paths.metadata / "releases/current.json")).write_text(
        json.dumps({"previous": "/opt/miautrix-itflow-mcp/releases/previous"}),
        encoding="utf-8",
    )
    backup = paths.resolve(paths.state / "backups/old.sqlite3")
    backup.write_bytes(b"fake backup")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    (paths.resolve(paths.metadata / "releases/old.json")).write_text(
        json.dumps({"backup": "old.sqlite3", "sha256": digest}), encoding="utf-8"
    )
    os.utime(releases / "current", (1_700_000_004, 1_700_000_004))
    os.utime(releases / "previous", (1_700_000_003, 1_700_000_003))
    os.utime(releases / "recent", (1_700_000_002, 1_700_000_002))
    os.utime(releases / "old", (1_700_000_001, 1_700_000_001))

    fake = FakeSystem(paths)
    _prune(fake, keep=1)

    assert {path.name for path in releases.iterdir()} == {"current", "previous"}
    assert not backup.exists()
    assert not paths.resolve(paths.metadata / "releases/old.json").exists()
    assert fake.database_users == ["miautrix-itflow-mcp"]


@pytest.mark.parametrize("interrupt", ["keyboard", "sigterm"])
def test_interrupts_roll_back_applied_actions(interrupt: str, tmp_path: Path) -> None:
    root = tmp_path / interrupt
    paths = Paths(root=root)
    (root / "etc").mkdir(parents=True)
    (root / "var/lib/miautrix-itflow-mcp-deploy").mkdir(parents=True)
    paths.resolve(paths.metadata).chmod(0o700)
    config = paths.etc / "deploy.env"
    paths.resolve(config).parent.mkdir(parents=True)
    paths.resolve(config).write_text("MCP_BIND=127.0.0.1\n", encoding="utf-8")
    initial = _tree(root)
    fake = FakeSystem(paths)
    if interrupt == "keyboard":
        interrupt_action = Action(
            "keyboard interrupt",
            lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
            lambda: None,
        )
    else:
        interrupt_action = Action(
            "SIGTERM",
            lambda: signal.raise_signal(signal.SIGTERM),
            lambda: None,
        )
    actions = [
        _file_action(fake, config, b"MCP_BIND=10.1.2.3\n", 0o640),
        interrupt_action,
    ]
    with pytest.raises(DeployError, match="failed at"):
        Runner(fake, paths.metadata / "interrupted.json").execute("configure", actions)
    assert _tree(root) == initial


def test_cli_parser_accepts_documented_deploy_commands() -> None:
    cases = [
        ["--dry-run", "install", "--bundle", "deploy"],
        [
            "configure",
            "--bind",
            "10.11.1.5",
            "--allowed-sources",
            "10.11.1.0/24",
            "--cert",
            "cert",
            "--key",
            "key",
            "--ca",
            "ca",
            "--config",
            "/itflow/config.php",
            "--uploads",
            "/itflow/uploads",
            "--mariadb-dir",
            "/run/mysqld",
        ],
        ["--dry-run", "upgrade", "--bundle", "deploy"],
        ["rollback", "--yes"],
        ["clear-interrupted"],
        ["status"],
        ["check"],
    ]
    for case in cases:
        assert _parser().parse_args(case).command


def test_failure_matrix_covers_every_mutating_cli_subcommand() -> None:
    command_parser = _parser()
    subparsers = next(
        action
        for action in command_parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    mutating_commands = set(subparsers.choices) - {"status", "check", "clear-interrupted"}
    failure_matrix_operations = {"install", "configure", "upgrade", "rollback"}
    assert failure_matrix_operations == mutating_commands


def test_deploy_files_are_lf() -> None:
    root = Path(__file__).resolve().parents[2]
    attrs = (root / ".gitattributes").read_text(encoding="utf-8")
    assert "deploy/** text eol=lf" in attrs
    for path in (root / "deploy").rglob("*"):
        if path.is_file() and path.suffix in {".py", ".sh", ".example"}:
            assert b"\r\n" not in path.read_bytes(), path.name


def test_system_boundary_owns_process_and_platform_io() -> None:
    source = (ROOT / "deploy/mcp_deploy.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden_modules = {"os", "shutil", "subprocess", "sqlite3", "time", "tempfile"}
    violations: list[str] = []

    class BoundaryVisitor(ast.NodeVisitor):
        system_depth = 0

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            if node.name == "System":
                self.system_depth += 1
                self.generic_visit(node)
                self.system_depth -= 1
                return
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            if self.system_depth == 0:
                if isinstance(node.func, ast.Name) and node.func.id == "open":
                    violations.append(f"open at line {node.lineno}")
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in forbidden_modules
                ):
                    violations.append(f"{node.func.value.id} at line {node.lineno}")
            self.generic_visit(node)

        def visit_Attribute(self, node: ast.Attribute) -> None:
            if (
                self.system_depth == 0
                and isinstance(node.value, ast.Name)
                and node.value.id in forbidden_modules
            ):
                violations.append(f"{node.value.id} at line {node.lineno}")
            self.generic_visit(node)

    BoundaryVisitor().visit(tree)
    assert not violations, "System boundary violations: " + ", ".join(violations)


_FORBIDDEN_FILESYSTEM_METHODS = {
    "mkdir",
    "unlink",
    "rename",
    "replace",
    "chmod",
    "exists",
    "is_file",
    "is_dir",
    "is_symlink",
    "stat",
    "lstat",
    "iterdir",
    "glob",
    "rglob",
    "symlink_to",
    "readlink",
    "touch",
    "rmdir",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
}


def _filesystem_violations(source: str) -> set[str]:
    tree = ast.parse(source)
    violations: set[str] = set()

    class FileBoundaryVisitor(ast.NodeVisitor):
        function = "module"
        system_class = False

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            previous = self.system_class
            self.system_class = self.system_class or node.name == "System"
            self.generic_visit(node)
            self.system_class = previous

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            previous = self.function
            if previous == "module":
                self.function = node.name
            self.generic_visit(node)
            self.function = previous

        def visit_Call(self, node: ast.Call) -> None:
            if not self.system_class and isinstance(node.func, ast.Attribute):
                name = node.func.attr
                via_system = (
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "system"
                ) or (
                    isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "system"
                )
                via_paths = (
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "paths"
                ) or (
                    isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "paths"
                )
                is_string_replace = (
                    name == "replace"
                    and self.function == "resolve"
                    and isinstance(node.func.value, ast.Call)
                    and isinstance(node.func.value.func, ast.Name)
                    and node.func.value.func.id == "str"
                )
                is_read_or_write = name.startswith(("read_", "write_"))
                if (
                    (name in _FORBIDDEN_FILESYSTEM_METHODS or is_read_or_write)
                    and not is_string_replace
                    and not via_system
                ):
                    violations.add(self.function)
                if name == "resolve" and (not via_paths or not node.args):
                    violations.add(self.function)
                if name == "resolve" and any(keyword.arg == "strict" for keyword in node.keywords):
                    violations.add(self.function)
            self.generic_visit(node)

    FileBoundaryVisitor().visit(tree)
    return violations


def test_filesystem_calls_are_routed_through_system() -> None:
    source = (ROOT / "deploy/mcp_deploy.py").read_text(encoding="utf-8")
    violations = _filesystem_violations(source)
    assert violations <= ALLOWED_FILE_IO_FUNCTIONS, (
        "Unexpected filesystem access outside System: " + ", ".join(sorted(violations))
    )


@pytest.mark.parametrize("method", sorted(_FORBIDDEN_FILESYSTEM_METHODS))
def test_filesystem_boundary_detects_planted_method_calls(method: str) -> None:
    assert _filesystem_violations(f"def planted():\n    target.{method}()\n") == {"planted"}


@pytest.mark.parametrize("call", ["target.resolve()", "target.resolve(strict=True)"])
def test_filesystem_boundary_detects_unapproved_resolve(call: str) -> None:
    assert _filesystem_violations(f"def planted():\n    {call}\n") == {"planted"}


def test_filesystem_boundary_allows_paths_resolve_and_system_reads() -> None:
    assert not _filesystem_violations(
        "def allowed(paths, system, path):\n    paths.resolve(path)\n    system.read_text(path)\n"
    )


def test_runbook_deploy_cli_commands_parse() -> None:
    runbook = (Path(__file__).resolve().parents[2] / "docs/RUNBOOK.md").read_text(
        encoding="utf-8-sig"
    )
    commands = [
        line.strip()
        for line in runbook.splitlines()
        if "mcp_deploy.py" in line and line.strip().startswith(("sudo ", "python3 "))
    ]
    assert commands
    for command in commands:
        parts = shlex.split(command)
        if parts[0] == "sudo":
            parts.pop(0)
        assert parts[:2] == ["python3", "-I"]
        script_index = next(
            index for index, part in enumerate(parts) if part.endswith("mcp_deploy.py")
        )
        args = parts[script_index + 1 :]
        normalized = [
            "10.11.1.5"
            if part == "$LXC_IP"
            else "10.11.1.0/24"
            if part == "$ALLOWED_SOURCE_CIDR"
            else part
            for part in args
        ]
        _parser().parse_args(normalized)

    helper_commands = [
        line.strip()
        for line in runbook.splitlines()
        if "database-helper.py" in line and line.strip().startswith("sudo runuser ")
    ]
    assert helper_commands
    for command in helper_commands:
        parts = shlex.split(command)
        helper_index = next(
            index for index, part in enumerate(parts) if part.endswith("database-helper.py")
        )
        _database_helper_parser().parse_args(parts[helper_index + 1 :])

    remote_commands = [
        line.strip()
        for line in runbook.splitlines()
        if "mcp_deploy.py" in line and line.strip().startswith("ssh ")
    ]
    for command in remote_commands:
        script_index = command.index("mcp_deploy.py") + len("mcp_deploy.py")
        command_end = command.find(" && ", script_index)
        raw_args = command[script_index : command_end if command_end >= 0 else None]
        normalized = raw_args.replace('\\"', '"').replace("\\$", "$")
        args = shlex.split(normalized)
        args = [
            "10.11.1.5"
            if part == "$LXC_IP"
            else "10.11.1.0/24"
            if part == "$ALLOWED_SOURCE_CIDR"
            else part
            for part in args
        ]
        _parser().parse_args(args)

    application_commands = [
        line.strip()
        for line in runbook.splitlines()
        if "miautrix-itflow-mcp " in line
        and line.strip().startswith("sudo ")
        and "new-token" in line
    ]
    assert application_commands
    for command in application_commands:
        parts = shlex.split(command)
        executable = max(
            index for index, part in enumerate(parts) if part.endswith("miautrix-itflow-mcp")
        )
        _application_parser().parse_args(parts[executable + 1 :])
