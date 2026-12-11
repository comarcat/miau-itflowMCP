from __future__ import annotations

import ast
import hashlib
import os
import shlex
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from deploy.mcp_deploy import (  # noqa: E402
    Action,
    DeployError,
    FakeSystem,
    Paths,
    Runner,
    _actions_for_install,
    _parser,
    _unfinished_rollback,
    _upgrade_actions,
)


def _bundle(root: Path) -> Path:
    bundle = root / "bundle"
    (bundle / "wheelhouse").mkdir(parents=True)
    files = {
        "app-1.0.0-py3-none-any.whl": b"fake wheel",
        "TARGET": b"python=3.13\narchitecture=x86_64\n",
        "requirements.txt": b"",
        "server.env.example": b"ITFLOW_BASE_URL=https://itflow.example\nITFLOW_API_KEY_FILE=/etc/miautrix-itflow-mcp/itflow-api-key\nMCP_IDENTITIES_FILE=/etc/miautrix-itflow-mcp/identities.toml\nMCP_ALLOWED_CLIENT_IDS=0\nMCP_DB_PATH=/var/lib/miautrix-itflow-mcp/state.sqlite3\nMCP_TRANSPORT=http\nMCP_READ_ONLY=true\n",
    }
    hashes: list[str] = []
    for name, data in files.items():
        (bundle / name).write_bytes(data)
        hashes.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (bundle / "SHA256SUMS").write_text("\n".join(hashes) + "\n", encoding="utf-8")
    return bundle


def _tree(root: Path) -> dict[str, tuple[str, int, bytes | str | None]]:
    result: dict[str, tuple[str, int, bytes | str | None]] = {}
    if not root.exists():
        return result
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", 0, os.readlink(path))
        elif path.is_file():
            result[relative] = ("file", path.stat().st_mode & 0o777, path.read_bytes())
        else:
            result[relative] = ("directory", path.stat().st_mode & 0o777, None)
    return result


@pytest.mark.parametrize("failure_kind", ["before", "middle"])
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
        else:
            fake.fail_mid_action_at = action_index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "journal.json").execute("install", failure_actions)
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


@pytest.mark.parametrize("failure_kind", ["before", "middle"])
def test_every_upgrade_action_rolls_back(failure_kind: str, tmp_path: Path) -> None:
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
    actions = _upgrade_actions(
        planner,
        bundle,
        "next-release",
        paths.base / "releases/previous",
        paths.base / "releases/next-release",
        paths.state / "state.sqlite3",
        paths.metadata / "backups/next-release.sqlite3",
        1,
        False,
        {},
    )
    for index in range(len(actions)):
        case_root = tmp_path / f"upgrade-{failure_kind}-{index}"
        shutil.copytree(initial_root, case_root)
        fake = FakeSystem(Paths(root=case_root))
        case_actions = _upgrade_actions(
            fake,
            bundle,
            "next-release",
            fake.paths.base / "releases/previous",
            fake.paths.base / "releases/next-release",
            fake.paths.state / "state.sqlite3",
            fake.paths.metadata / "backups/next-release.sqlite3",
            1,
            False,
            {},
        )
        if failure_kind == "before":
            fake.fail_action_at = index
        else:
            fake.fail_mid_action_at = index
        with pytest.raises(DeployError) as failure:
            Runner(fake, fake.paths.metadata / "journal.json").execute("upgrade", case_actions)
        assert _tree(case_root) == initial, (
            failure_kind,
            index,
            case_actions[index].name,
            str(failure.value),
        )


def test_runner_continues_undo_after_one_undo_fails(tmp_path: Path) -> None:
    paths = Paths(root=tmp_path / "system")
    paths.root.mkdir()
    (paths.root / "var/lib").mkdir(parents=True)
    fake = FakeSystem(paths)
    events: list[str] = []
    actions = [
        Action("one", lambda: events.append("apply-one"), lambda: events.append("undo-one"), {}),
        Action(
            "two",
            lambda: events.append("apply-two"),
            lambda: (_ for _ in ()).throw(RuntimeError("bad undo")),
            {},
        ),
        Action(
            "three",
            lambda: (_ for _ in ()).throw(RuntimeError("action failed")),
            lambda: events.append("undo-three"),
            {},
        ),
    ]
    with pytest.raises(DeployError):
        Runner(fake, paths.metadata / "journal.json").execute("configure", actions)
    assert events[-2:] == ["undo-three", "undo-one"]


def test_unfinished_journal_restores_state_after_simulated_power_cut(tmp_path: Path) -> None:
    paths = Paths(root=tmp_path / "system")
    paths.root.mkdir()
    (paths.root / "var/lib").mkdir(parents=True)
    fake = FakeSystem(paths)
    file = paths.etc / "deploy.env"
    old = fake.snapshot([file])
    fake.write_atomic(file, b"MCP_BIND=10.1.2.3\n")
    journal = paths.metadata / "journal.json"
    local_journal = fake.paths.resolve(journal)
    local_journal.parent.mkdir(parents=True)
    local_journal.write_text(
        '{"operation":"configure","actions":[{"name":"env","recovery":{"type":"snapshot","state":{"'
        + str(file)
        + '":{"type":"missing"}}}}]}',
        encoding="utf-8",
    )
    _unfinished_rollback(fake)
    assert fake.read(file) is None
    assert not local_journal.exists()
    assert old[str(file)]["type"] == "missing"  # type: ignore[index]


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
        ["rollback", "--unfinished"],
        ["status"],
        ["check"],
    ]
    for case in cases:
        assert _parser().parse_args(case).command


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
