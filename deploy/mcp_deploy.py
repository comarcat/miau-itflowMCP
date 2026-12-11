#!/usr/bin/env python3
"""Transactional deployment for miautrix-itflow-mcp (Python 3.12+, stdlib only)."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib
import ipaddress
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import typing
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath


class DeployError(RuntimeError):
    """A deployment operation failed safely."""


_BASE_PATH = PurePosixPath("/opt/miautrix-itflow-mcp")
_ETC_PATH = PurePosixPath("/etc/miautrix-itflow-mcp")
_STATE_PATH = PurePosixPath("/var/lib/miautrix-itflow-mcp")
_METADATA_PATH = PurePosixPath("/var/lib/miautrix-itflow-mcp-deploy")
_UNIT_PATH = PurePosixPath("/etc/systemd/system/miautrix-itflow-mcp.service")
_DROPIN_PATH = PurePosixPath(
    "/etc/systemd/system/miautrix-itflow-mcp.service.d/10-miautrix-deploy.conf"
)
_WRAPPER_PATH = PurePosixPath("/usr/local/sbin/miautrix-itflow-mcp-check")
_ISOLATION_PATH = PurePosixPath("/usr/local/lib/miautrix-itflow-mcp/check-isolation.py")
_DATABASE_HELPER_PATH = PurePosixPath("/usr/local/lib/miautrix-itflow-mcp/database-helper.py")


@dataclasses.dataclass(frozen=True, slots=True)
class Paths:
    """Filesystem layout; tests inject an isolated root directory."""

    root: Path = Path("/")
    base: Path = _BASE_PATH  # type: ignore[assignment]
    etc: Path = _ETC_PATH  # type: ignore[assignment]
    state: Path = _STATE_PATH  # type: ignore[assignment]
    metadata: Path = _METADATA_PATH  # type: ignore[assignment]
    unit: Path = _UNIT_PATH  # type: ignore[assignment]
    dropin: Path = _DROPIN_PATH  # type: ignore[assignment]
    wrapper: Path = _WRAPPER_PATH  # type: ignore[assignment]
    isolation: Path = _ISOLATION_PATH  # type: ignore[assignment]
    database_helper: Path = _DATABASE_HELPER_PATH  # type: ignore[assignment]

    def resolve(self, path: Path) -> Path:
        """Map an absolute production path below the injected test root."""
        posix_path = PurePosixPath(str(path).replace("\\", "/"))
        if not posix_path.is_absolute():
            raise DeployError(f"Deployment path must be absolute: {path}")
        return self.root.joinpath(*posix_path.relative_to("/").parts)


@dataclasses.dataclass(frozen=True, slots=True)
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class System:
    """Only boundary for process and filesystem access."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths

    def run(
        self,
        argv: Sequence[str],
        *,
        input_text: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        if not argv or any(not isinstance(arg, str) for arg in argv):
            raise DeployError("Commands must be non-empty argument lists.")
        try:
            # This boundary accepts argv lists only and explicitly disables shell parsing.
            proc = subprocess.run(  # noqa: S603 -- shell=False; callers build argument arrays.
                list(argv),
                input=input_text,
                env=None if env is None else os.environ | dict(env),
                text=True,
                capture_output=True,
                check=False,
            )
        except OSError as exc:
            raise DeployError(f"Could not run {argv[0]}.") from exc
        return Result(proc.returncode, proc.stdout, proc.stderr)

    def command_exists(self, command: str) -> bool:
        return shutil.which(command) is not None

    def is_root(self) -> bool:
        return os.name == "posix" and getattr(os, "geteuid", lambda: 0)() == 0

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def release_timestamp(self) -> str:
        return time.strftime("%Y%m%d%H%M%S", time.gmtime(self.now()))

    def run_database_helper(
        self,
        release: Path,
        operation: str,
        *,
        database: Path | None = None,
        name: str | None = None,
        digest: str | None = None,
    ) -> dict[str, object]:
        argv = [
            "runuser",
            "-u",
            "miautrix-itflow-mcp",
            "--",
            str(self.paths.resolve(release / "venv/bin/python")),
            "-I",
            str(self.paths.resolve(self.paths.database_helper)),
            operation,
            "--state-dir",
            str(self.paths.resolve(self.paths.state)),
        ]
        if database is not None:
            argv.extend(["--database", str(self.paths.resolve(database))])
        if name is not None:
            argv.extend(["--name", name])
        if digest is not None:
            argv.extend(["--sha256", digest])
        result = self.run(argv)
        if result.returncode:
            raise DeployError(f"Database helper {operation} failed.")
        try:
            value = json.loads(result.stdout)
        except ValueError as exc:
            raise DeployError("Database helper returned invalid metadata.") from exc
        if not isinstance(value, dict):
            raise DeployError("Database helper returned invalid metadata.")
        return value

    def schema_version(self, release: Path, database: Path) -> int | None:
        result = self.run_database_helper(release, "schema", database=database)
        schema = result.get("schema")
        return None if schema is None else int(schema)

    def backup_database(self, release: Path, database: Path, name: str) -> dict[str, object]:
        return self.run_database_helper(release, "backup", database=database, name=name)

    def restore_database(self, release: Path, database: Path, name: str, digest: str) -> None:
        self.run_database_helper(release, "restore", database=database, name=name, digest=digest)

    def delete_backup(self, release: Path, name: str, digest: str | None = None) -> None:
        self.run_database_helper(release, "delete", name=name, digest=digest)

    def initialize_backup_directory(self, release: Path) -> None:
        self.run_database_helper(release, "init")

    def remove_empty_backup_directory(self, release: Path) -> None:
        self.run_database_helper(release, "remove-empty")

    def list_backups(self, release: Path) -> list[str]:
        result = self.run_database_helper(release, "list")
        backups = result.get("backups")
        if not isinstance(backups, list) or any(not isinstance(name, str) for name in backups):
            raise DeployError("Database helper returned invalid backup metadata.")
        return backups

    def read(self, path: Path) -> bytes | None:
        target = self.paths.resolve(path)
        try:
            return target.read_bytes()
        except FileNotFoundError:
            return None

    def read_external(self, path: Path) -> bytes:
        try:
            return path.read_bytes()
        except OSError as exc:
            raise DeployError("A supplied deployment input file cannot be read.") from exc

    def external_file_exists(self, path: Path) -> bool:
        return path.is_file()

    def external_dir_exists(self, path: Path) -> bool:
        return path.is_dir()

    def resolve_external(self, path: Path) -> Path:
        return path.resolve()

    def external_files(self, directory: Path, pattern: str) -> list[Path]:
        return list(directory.glob(pattern))

    def make_directory(
        self,
        path: Path,
        *,
        parents: bool = True,
        exist_ok: bool = True,
        mode: int = 0o755,
    ) -> None:
        self.paths.resolve(path).mkdir(parents=parents, exist_ok=exist_ok, mode=mode)

    def path_exists(self, path: Path) -> bool:
        return path.exists()

    def is_file(self, path: Path) -> bool:
        return path.is_file()

    def is_dir(self, path: Path) -> bool:
        return path.is_dir()

    def list_dirs(self, path: Path) -> list[Path]:
        return [item for item in path.iterdir() if item.is_dir()]

    def modification_time(self, path: Path) -> float:
        return path.stat().st_mtime

    def resolved(self, path: Path, *, strict: bool = False) -> Path:
        return path.resolve(strict=strict)

    def is_symlink(self, path: Path) -> bool:
        return path.is_symlink()

    def resolve_link(self, path: Path) -> Path:
        link = self.paths.resolve(path)
        if link.is_symlink():
            target = Path(os.readlink(link))
            candidate = target if target.is_absolute() else link.parent / target
            return candidate.resolve()
        marker = self.read(path)
        prefix = b"FAKE-SYMLINK:"
        if marker is not None and marker.startswith(prefix):
            target = Path(marker[len(prefix) :].decode("utf-8"))
            return self.paths.resolve(target)
        raise DeployError(f"Expected a release symlink at {path}.")

    def remove_external_file(self, path: Path) -> None:
        path.unlink(missing_ok=True)

    def write_atomic(self, path: Path, data: bytes, mode: int = 0o644) -> None:
        target = self.paths.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent == self.paths.resolve(self.paths.metadata):
            os.chmod(target.parent, 0o700)
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp, mode)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)

    def chown(self, path: Path, user: str, group: str) -> None:
        chown = getattr(os, "chown", None)
        if chown is None:
            raise DeployError("Changing ownership is not supported on this platform.")
        target = self.paths.resolve(path)
        pwd_module = importlib.import_module("pwd")
        grp_module = importlib.import_module("grp")
        chown(
            target,
            pwd_module.getpwnam(user).pw_uid,
            grp_module.getgrnam(group).gr_gid,
            follow_symlinks=False,
        )

    def chmod(self, path: Path, mode: int) -> None:
        os.chmod(self.paths.resolve(path), mode, follow_symlinks=False)

    def symlink_swap(self, link: Path, target: Path) -> None:
        link_path = self.paths.resolve(link)
        target_path = self.paths.resolve(target)
        link_path.parent.mkdir(parents=True, exist_ok=True)
        temp = link_path.with_name(f".{link_path.name}.{os.getpid()}.next")
        temp.unlink(missing_ok=True)
        temp.symlink_to(os.path.relpath(target_path, link_path.parent))
        os.replace(temp, link_path)

    def remove_tree(self, path: Path) -> None:
        target = self.paths.resolve(path)

        def writable(function: Callable[..., object], name: str, error: object) -> None:
            del error
            os.chmod(name, 0o700)
            function(name)

        if target.exists():
            shutil.rmtree(target, onerror=writable)

    def remove_file(self, path: Path) -> None:
        self.paths.resolve(path).unlink(missing_ok=True)

    def user_exists(self, username: str) -> bool:
        return self.run(["getent", "passwd", username]).returncode == 0

    def now(self) -> float:
        return time.time()

    def snapshot(self, paths: Sequence[Path]) -> dict[str, object]:
        values: dict[str, object] = {}
        for path in paths:
            target = self.paths.resolve(path)
            if target.is_symlink():
                values[str(path)] = {"type": "symlink", "target": os.readlink(target)}
            elif target.is_file():
                info = target.stat(follow_symlinks=False)
                values[str(path)] = {
                    "type": "file",
                    "data": target.read_bytes().hex(),
                    "mode": stat.S_IMODE(info.st_mode),
                    "uid": info.st_uid,
                    "gid": info.st_gid,
                    "owner": getattr(self, "owners", {}).get(str(path)),
                }
            elif target.exists():
                info = target.stat(follow_symlinks=False)
                values[str(path)] = {
                    "type": "directory",
                    "mode": stat.S_IMODE(info.st_mode),
                    "uid": info.st_uid,
                    "gid": info.st_gid,
                    "owner": getattr(self, "owners", {}).get(str(path)),
                }
            else:
                values[str(path)] = {"type": "missing"}
        return values

    def restore_snapshot(self, snapshot: Mapping[str, object]) -> None:
        for raw_path, raw_state in snapshot.items():
            path = Path(raw_path)
            target = self.paths.resolve(path)
            state = typing.cast(dict[str, object], raw_state)
            kind = state["type"]
            owners = getattr(self, "owners", None)
            if owners is not None:
                owner = state.get("owner")
                if owner is None:
                    owners.pop(raw_path, None)
                else:
                    owners[raw_path] = tuple(typing.cast(list[str] | tuple[str, str], owner))
            if kind == "missing":
                if target.is_dir() and not target.is_symlink():
                    self.remove_tree(path)
                else:
                    if target.exists() and not target.is_symlink():
                        target.chmod(target.stat().st_mode | stat.S_IWUSR)
                    target.unlink(missing_ok=True)
            elif kind == "file":
                self.write_atomic(
                    path,
                    bytes.fromhex(typing.cast(str, state["data"])),
                    int(typing.cast(int, state["mode"])),
                )
                if hasattr(os, "chown"):
                    os.chown(
                        target,
                        typing.cast(int, state.get("uid", -1)),
                        typing.cast(int, state.get("gid", -1)),
                        follow_symlinks=False,
                    )
            elif kind == "symlink":
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(f".{target.name}.restore")
                temp.unlink(missing_ok=True)
                temp.symlink_to(typing.cast(str, state["target"]))
                os.replace(temp, target)
            elif kind == "directory":
                target.mkdir(parents=True, exist_ok=True)
                os.chmod(target, int(typing.cast(int, state.get("mode", 0o755))))
                if hasattr(os, "chown"):
                    os.chown(
                        target,
                        typing.cast(int, state.get("uid", -1)),
                        typing.cast(int, state.get("gid", -1)),
                        follow_symlinks=False,
                    )


@dataclasses.dataclass(slots=True)
class Action:
    name: str
    apply: Callable[[], None]
    undo: Callable[[], None]
    recovery: dict[str, object]


class Runner:
    """Apply actions with reverse-order undo and a small interruption marker."""

    def __init__(self, system: System, marker: Path) -> None:
        self.system = system
        self.marker = marker
        self.applied: list[Action] = []
        self.undo_errors: list[str] = []

    def execute(
        self,
        operation: str,
        actions: Sequence[Action],
        *,
        dry_run: bool = False,
        release: str = "",
    ) -> None:
        if dry_run:
            for action in actions:
                sys.stdout.write(f"Would {action.name}\n")
            return
        old_term = signal.getsignal(signal.SIGTERM)

        def interrupt(_signum: int, _frame: object) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, interrupt)
        try:
            if self.system.read(self.marker) is not None:
                raise DeployError(
                    "The last operation was interrupted; restore the LXC snapshot, "
                    "or inspect the host and use clear-interrupted."
                )
            self.system.write_atomic(
                self.marker,
                json.dumps(
                    {"operation": operation, "release": release, "time": self.system.now()},
                    sort_keys=True,
                ).encode(),
                0o600,
            )
            for index, action in enumerate(actions):
                # Add before apply so the half-completed action is always undone.
                self.applied.append(action)
                before = getattr(self.system, "before_action", None)
                if before is not None:
                    before(index)
                action.apply()
                after = getattr(self.system, "after_action", None)
                if after is not None:
                    after(index)
                after_checkpoint = getattr(self.system, "after_checkpoint", None)
                if after_checkpoint is not None:
                    after_checkpoint(index)
            self.system.remove_file(self.marker)
        except (Exception, KeyboardInterrupt) as exc:
            action_name = self.applied[-1].name if self.applied else "marker"
            errors = self.undo() if self.applied else []
            detail = f"{operation} failed at {action_name}: {exc}"
            if errors:
                detail += "; undo failures: " + "; ".join(errors)
            else:
                self.system.remove_file(self.marker)
            raise DeployError(detail) from exc
        finally:
            signal.signal(signal.SIGTERM, old_term)

    def undo(self) -> list[str]:
        errors: list[str] = []
        for action in reversed(self.applied):
            try:
                action.undo()
            except Exception as exc:  # keep restoring other state
                errors.append(f"{action.name}: {exc}")
        self.applied.clear()
        return errors


def _strict_env(system: System, path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    raw = system.read(path)
    if raw is None:
        return result
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if (
            not sep
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
            or any(c in value for c in "'\"`$\\")
        ):
            raise DeployError(f"Invalid environment syntax in {path}.")
        result[key] = value
    return result


def _host(bind: str) -> str:
    return f"[{bind}]" if ":" in bind and not bind.startswith("[") else bind


def _validate_lan_values(bind: str, sources: str) -> None:
    try:
        address = ipaddress.ip_address(bind)
    except ValueError as exc:
        raise DeployError("LAN bind must be one specific private IP address.") from exc
    private_networks = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("fc00::/7"),
    )
    if (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or not any(
            network.version == address.version and address in network
            for network in private_networks
        )
    ):
        raise DeployError("LAN bind must be a private unicast IP address.")
    for value in sources.split(","):
        try:
            network = ipaddress.ip_network(value.strip(), strict=True)
        except ValueError as exc:
            raise DeployError(
                "MCP_ALLOWED_SOURCES must contain strict private CIDR values."
            ) from exc
        is_loopback = network.is_loopback
        if network.version != address.version or not (
            is_loopback
            or any(
                allowed.version == network.version and network.subnet_of(allowed)
                for allowed in private_networks
            )
        ):
            raise DeployError("MCP_ALLOWED_SOURCES contains a public or mismatched network.")
        if not is_loopback and network.prefixlen < (16 if network.version == 4 else 48):
            raise DeployError("MCP_ALLOWED_SOURCES network is wider than the supported prefix.")


def _check_openssl(system: System, argv: Sequence[str]) -> None:
    result = system.run(argv)
    if result.returncode:
        raise DeployError(f"TLS validation failed: {Path(argv[1]).name}.")


def _health_url(env: Mapping[str, str]) -> tuple[str, Path | None]:
    bind = env.get("MCP_BIND", "127.0.0.1")
    port = env.get("MCP_PORT", "8765")
    tls = bool(env.get("MCP_TLS_CERT_FILE") and env.get("MCP_TLS_KEY_FILE"))
    cert = Path(env["MCP_TLS_CERT_FILE"]) if tls else None
    ca = cert.parent / "client-ca.pem" if cert is not None else None
    return f"{'https' if tls else 'http'}://{_host(bind)}:{port}/healthz", ca


def _health(system: System, env: Mapping[str, str]) -> None:
    url, ca = _health_url(env)
    args = ["curl", "--fail", "--silent", "--max-time", "2"]
    if ca is not None:
        args += ["--cacert", str(ca)]
    args.append(url)
    for _ in range(30):
        if (
            system.run(
                ["systemctl", "is-active", "--quiet", "miautrix-itflow-mcp.service"]
            ).returncode
            == 0
        ) and system.run(args).returncode == 0:
            return
        system.sleep(1)
    raise DeployError("Service failed its bounded health and stability check.")


def _check_release_name(name: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        raise DeployError("Unsafe release name.")


def _database_path(system: System, path: Path) -> Path:
    """Accept only a database located below the dedicated service state directory."""
    lexical = PurePosixPath(str(path))
    state = PurePosixPath(str(system.paths.state))
    if (
        not lexical.is_absolute()
        or ".." in lexical.parts
        or lexical == state
        or state not in lexical.parents
    ):
        raise DeployError("MCP_DB_PATH must be inside the service state directory.")
    return Path(str(lexical))


def _resolved_release(paths: Paths, system: System, name: str) -> Path:
    _check_release_name(name)
    releases = paths.resolve(paths.base / "releases")
    release = system.resolved(releases / name, strict=True)
    if release.parent != releases or not system.is_dir(release):
        raise DeployError("Release path escapes releases directory.")
    return paths.base / "releases" / name


def _file_action(system: System, path: Path, content: bytes, mode: int) -> Action:
    captured_paths = [path]
    parent = path.parent
    while not system.path_exists(Path(parent)):
        captured_paths.append(parent)
        parent = parent.parent
    old = system.snapshot(captured_paths)

    def apply() -> None:
        system.write_atomic(path, content, mode)

    def undo() -> None:
        system.restore_snapshot(old)

    return Action(f"write {path}", apply, undo, {"type": "snapshot", "state": old})


def _owner_action(system: System, path: Path, user: str, group: str, mode: int) -> Action:
    old = system.snapshot([path])

    def apply() -> None:
        system.chown(path, user, group)
        system.chmod(path, mode)

    def undo() -> None:
        system.restore_snapshot(old)

    return Action(
        f"set owner and mode for {path}",
        apply,
        undo,
        {"type": "snapshot", "state": old},
    )


def _snapshot_action(
    system: System, paths: Sequence[Path], after_restore: Callable[[], None] | None = None
) -> Action:
    old = system.snapshot(paths)

    def noop() -> None:
        return

    def undo() -> None:
        system.restore_snapshot(old)
        if after_restore is not None:
            after_restore()

    return Action(
        "save pre-operation state",
        noop,
        undo,
        {"type": "snapshot", "state": old},
    )


def _load_bundle(system: System, bundle: Path) -> tuple[list[Path], Path]:
    sums = bundle / "SHA256SUMS"
    if not system.external_file_exists(sums):
        raise DeployError("Bundle SHA256SUMS is missing.")
    for line in system.read_external(sums).decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        candidate = system.resolve_external(bundle / name)
        bundle_resolved = system.resolve_external(bundle)
        if candidate.parent != bundle_resolved and bundle_resolved not in candidate.parents:
            raise DeployError("Bundle checksum path escapes its directory.")
        if (
            not system.external_file_exists(candidate)
            or hashlib.sha256(system.read_external(candidate)).hexdigest() != digest
        ):
            raise DeployError(f"Bundle checksum failed for {name}.")
    wheels = system.external_files(bundle, "*.whl")
    requirements = bundle / "requirements.txt"
    helper = bundle / "database_helper.py"
    if (
        len(wheels) != 1
        or not system.external_file_exists(requirements)
        or not system.external_file_exists(helper)
        or not system.external_dir_exists(bundle / "wheelhouse")
    ):
        raise DeployError(
            "Bundle requires one application wheel, requirements.txt and wheelhouse/."
        )
    target_file = bundle / "TARGET"
    if not system.external_file_exists(target_file):
        raise DeployError("Bundle TARGET manifest is missing.")
    target = dict(
        line.split("=", 1)
        for line in system.read_external(target_file).decode("utf-8").splitlines()
        if "=" in line
    )
    machine = platform.machine()
    arch_map = {
        "AMD64": "x86_64",
        "x86_64": "x86_64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
    }
    expected_arch = arch_map.get(machine, machine)
    if target.get("python") != "3.13" or target.get("architecture") != expected_arch:
        raise DeployError("Bundle requires a different Python version or CPU architecture.")
    return wheels, requirements


def _systemd_unit(release: Path) -> bytes:
    executable = release / "venv/bin/miautrix-itflow-mcp"
    return f"""[Unit]
Description=Miautrix ITFlow MCP
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=3

[Service]
Type=simple
User=miautrix-itflow-mcp
Group=miautrix-itflow-mcp
WorkingDirectory=/var/lib/miautrix-itflow-mcp
EnvironmentFile=/etc/miautrix-itflow-mcp/server.env
EnvironmentFile=-/etc/miautrix-itflow-mcp/deploy.env
ExecStart={executable} run
ExecStartPre=/usr/local/lib/miautrix-itflow-mcp/check-isolation.py
Restart=on-failure
RestartSec=5
TimeoutStartSec=30
TimeoutStopSec=45
KillSignal=SIGTERM
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged @resources
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
CapabilityBoundingSet=
AmbientCapabilities=
InaccessiblePaths=/run/mysqld
ReadWritePaths=/var/lib/miautrix-itflow-mcp
UMask=0077

[Install]
WantedBy=multi-user.target
""".encode()


def _actions_for_install(system: System, bundle: Path, release: str) -> list[Action]:
    paths = system.paths
    wheels, requirements = _load_bundle(system, bundle)
    release_path = paths.base / "releases" / release
    state_paths = [
        paths.base / "current",
        paths.unit,
        paths.dropin,
        paths.etc / "deploy.env",
        paths.metadata,
    ]
    actions = [
        _snapshot_action(
            system,
            state_paths,
            lambda: system.run(["systemctl", "daemon-reload"]),
        )
    ]
    if not system.user_exists("miautrix-itflow-mcp"):

        def create_user() -> None:
            _checked(
                system,
                [
                    "useradd",
                    "--system",
                    "--user-group",
                    "--home",
                    str(paths.state),
                    "--no-create-home",
                    "--shell",
                    "/usr/sbin/nologin",
                    "miautrix-itflow-mcp",
                ],
            )

        def remove_user() -> None:
            if system.user_exists("miautrix-itflow-mcp"):
                _checked(system, ["userdel", "miautrix-itflow-mcp"])

        actions.append(
            Action(
                "create service user",
                create_user,
                remove_user,
                {"type": "user", "name": "miautrix-itflow-mcp"},
            )
        )
    for directory, mode in (
        (paths.base, 0o755),
        (paths.base / "releases", 0o755),
        (paths.unit.parent, 0o755),
        (paths.dropin.parent, 0o755),
        (paths.wrapper.parent, 0o755),
        (paths.isolation.parent, 0o755),
        (paths.etc, 0o710),
        (paths.state, 0o700),
        (paths.metadata, 0o700),
    ):

        def make_dir(path: Path = directory, permissions: int = mode) -> Action:
            old = system.snapshot([path])
            return Action(
                f"create {path}",
                lambda: system.make_directory(path, parents=True, exist_ok=True, mode=permissions),
                lambda: system.restore_snapshot(old),
                {"type": "snapshot", "state": old},
            )

        actions.append(make_dir())
    actions.append(_owner_action(system, paths.etc, "root", "miautrix-itflow-mcp", 0o710))
    actions.append(
        _owner_action(system, paths.state, "miautrix-itflow-mcp", "miautrix-itflow-mcp", 0o700)
    )
    for secret_path in (paths.etc / "itflow-api-key", paths.etc / "identities.toml"):
        if system.read(secret_path) is None:
            actions.append(_file_action(system, secret_path, b"", 0o600))
        actions.append(
            _owner_action(system, secret_path, "miautrix-itflow-mcp", "miautrix-itflow-mcp", 0o600)
        )
    server_env = paths.etc / "server.env"
    if system.read(server_env) is None:
        example = bundle / "server.env.example"
        if not system.external_file_exists(example):
            raise DeployError("Bundle server.env.example is missing.")
        actions.append(_file_action(system, server_env, system.read_external(example), 0o640))

    def build_release() -> None:
        target = paths.resolve(release_path)
        system.make_directory(release_path, parents=True, exist_ok=False)
        result = system.run(["python3", "-m", "venv", str(target / "venv")])
        if result.returncode:
            raise DeployError("Could not create release virtual environment.")
        pip = str(target / "venv/bin/pip")
        result = system.run(
            [
                pip,
                "install",
                "--no-index",
                "--find-links",
                str(bundle / "wheelhouse"),
                "--require-hashes",
                "--only-binary=:all:",
                "-r",
                str(requirements),
            ]
        )
        if result.returncode:
            raise DeployError("Offline dependency installation failed.")
        result = system.run([pip, "install", "--no-index", "--no-deps", str(wheels[0])])
        if result.returncode:
            raise DeployError("Application wheel installation failed.")

    def remove_release() -> None:
        system.remove_tree(release_path)

    actions.append(
        Action(
            f"build release {release}",
            build_release,
            remove_release,
            {"type": "remove", "path": str(release_path)},
        )
    )
    unit = _systemd_unit(release_path)
    actions.append(_file_action(system, paths.unit, unit, 0o644))
    deploy_env = b"MCP_BIND=127.0.0.1\nMCP_ALLOWED_SOURCES=\n"
    if system.read(paths.etc / "deploy.env") is None:
        actions.append(_file_action(system, paths.etc / "deploy.env", deploy_env, 0o640))
    actions.append(_file_action(system, paths.wrapper, _check_wrapper().encode(), 0o755))
    actions.append(_file_action(system, paths.isolation, _isolation_program().encode(), 0o755))
    helper_file = bundle / "database_helper.py"
    actions.append(
        _file_action(system, paths.database_helper, system.read_external(helper_file), 0o755)
    )
    actions.append(
        Action(
            "initialize service-owned database backup directory",
            lambda: system.initialize_backup_directory(release_path),
            lambda: system.remove_empty_backup_directory(release_path),
            {"type": "database-backup-directory"},
        )
    )
    bundle_digest = hashlib.sha256(system.read_external(bundle / "SHA256SUMS")).hexdigest().encode()
    actions.append(_file_action(system, release_path / ".bundle-sha256", bundle_digest, 0o444))
    candidate_unit = paths.resolve(paths.unit)
    actions.append(
        Action(
            "verify candidate unit",
            lambda: _checked(system, ["systemd-analyze", "verify", str(candidate_unit)]),
            lambda: None,
            {"type": "noop"},
        )
    )
    old_link = system.snapshot([paths.base / "current"])
    actions.append(
        Action(
            "activate release",
            lambda: system.symlink_swap(paths.base / "current", release_path),
            lambda: system.restore_snapshot(old_link),
            {"type": "snapshot", "state": old_link},
        )
    )
    actions.append(
        Action(
            "reload systemd manager",
            lambda: _checked(system, ["systemctl", "daemon-reload"]),
            lambda: None,
            {"type": "noop"},
        )
    )
    return actions


def _check_wrapper() -> str:
    return """#!/usr/bin/python3
import subprocess
command = [
    "systemd-run", "--quiet", "--wait", "--pipe", "--collect",
    "--property=User=miautrix-itflow-mcp",
    "--property=Group=miautrix-itflow-mcp",
    "--property=EnvironmentFile=/etc/miautrix-itflow-mcp/server.env",
    "--property=EnvironmentFile=-/etc/miautrix-itflow-mcp/deploy.env",
    "/opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp", "check",
]
raise SystemExit(subprocess.run(command, check=False).returncode)
"""


def _isolation_program() -> str:
    return """#!/usr/bin/python3
import os, socket, sys
config, uploads, socket_dir = sys.argv[1:4]
try:
    open(config, "rb").close()
    raise SystemExit("ITFlow config is accessible")
except PermissionError:
    pass
try:
    os.listdir(uploads)
    raise SystemExit("ITFlow uploads are accessible")
except (PermissionError, FileNotFoundError):
    pass
try:
    sock = socket.socket(socket.AF_UNIX)
    sock.connect(os.path.join(socket_dir, "mysqld.sock"))
    raise SystemExit("MariaDB socket is accessible")
except (PermissionError, FileNotFoundError):
    pass
except ConnectionRefusedError:
    raise SystemExit("MariaDB socket path is accessible")
"""


def _service_active(system: System) -> bool:
    return (
        system.run(["systemctl", "is-active", "--quiet", "miautrix-itflow-mcp.service"]).returncode
        == 0
    )


def _service_action(system: System, was_active: bool, command: str) -> Action:
    def run(desired: str) -> None:
        result = system.run(["systemctl", desired, "miautrix-itflow-mcp.service"])
        if result.returncode:
            raise DeployError(f"systemctl {desired} failed.")

    return Action(
        f"systemd {command}",
        lambda: run(command),
        lambda: run("start" if was_active else "stop"),
        {"type": "service", "active": was_active},
    )


def _install(system: System, args: argparse.Namespace) -> None:
    _preflight(system, args, require_root=True)
    bundle = system.resolve_external(Path(args.bundle))
    _load_bundle(system, bundle)
    release = args.release or system.release_timestamp()
    _check_release_name(release)
    current = system.paths.base / "current"
    if system.is_symlink(system.paths.resolve(current)):
        installed_name = system.resolve_link(current).name
        installed_digest = system.read(
            system.paths.base / "releases" / installed_name / ".bundle-sha256"
        )
        desired_digest = hashlib.sha256(system.read_external(bundle / "SHA256SUMS")).hexdigest()
        if installed_digest is not None and installed_digest.decode("ascii") == desired_digest:
            sys.stdout.write("Already installed from this identical bundle; no changes made.\n")
            return
        raise DeployError("An installation exists; use configure or upgrade.")
    actions = _actions_for_install(system, bundle, release)
    if args.dry_run:
        Runner(system, system.paths.metadata / "interrupted.json").execute(
            "install", actions, dry_run=True, release=release
        )
        return
    runner = Runner(system, system.paths.metadata / "interrupted.json")
    runner.execute("install", actions, release=release)
    sys.stdout.write("Installed. The service remains stopped until configuration is completed.\n")


def _checked(system: System, argv: Sequence[str]) -> None:
    result = system.run(argv)
    if result.returncode:
        raise DeployError(f"Command failed: {Path(argv[0]).name}.")


def _preflight(system: System, args: argparse.Namespace, *, require_root: bool) -> None:
    marker = system.paths.metadata / "interrupted.json"
    if args.command in {"install", "configure", "upgrade", "rollback"}:
        if system.read(marker) is not None and not args.dry_run:
            raise DeployError(
                "The last operation was interrupted; restore the LXC snapshot, or inspect "
                "the host and use clear-interrupted."
            )
        sys.stderr.write("Take an LXC snapshot before continuing.\n")
    if (
        require_root
        and not system.is_root()
        and not args.dry_run
        and system.paths.root == Path("/")
    ):
        raise DeployError("Run this operation as root.")
    # Validate prerequisites before changing anything; dry-run is useful without root.
    if system.paths.root == Path("/"):
        for command in ("python3", "sqlite3", "curl", "systemctl", "systemd-analyze"):
            if not system.command_exists(command) and not args.dry_run:
                apt_command = (
                    "apt-get update && apt-get install -y python3 python3-venv sqlite3 curl"
                )
                raise DeployError(f"Missing {command}; install with: {apt_command}")
        if not args.dry_run:
            check = system.run(
                [
                    "python3",
                    "-c",
                    (
                        "import sys, sqlite3, venv, ensurepip; "
                        "raise SystemExit(sys.version_info < (3, 12))"
                    ),
                ]
            )
            if check.returncode:
                raise DeployError(
                    "Python 3.12+ with venv/ensurepip is required; install python3 python3-venv."
                )


def _configure(system: System, args: argparse.Namespace) -> None:
    _preflight(system, args, require_root=True)
    bind = args.bind or "127.0.0.1"
    exposed = bind not in {"127.0.0.1", "::1", "localhost"}
    values: dict[str, str] = {
        "MCP_BIND": bind,
        "MCP_ALLOWED_SOURCES": args.allowed_sources or "",
        "MCP_TLS_CERT_FILE": "",
        "MCP_TLS_KEY_FILE": "",
        "MCP_ALLOWED_HOSTS": "",
    }
    if exposed:
        if not args.cert or not args.key or not args.ca or not args.allowed_sources:
            raise DeployError("LAN mode requires allowed sources, certificate, key and CA.")
        _validate_lan_values(bind, args.allowed_sources)
        ip_result = system.run(["ip", "-o", "address", "show"])
        if ip_result.returncode or not re.search(rf"\b{re.escape(bind)}/", ip_result.stdout):
            raise DeployError("LAN bind address is not assigned to a local interface.")
        if system.run(["ss", "-H", "-ltn", "sport = :8765"]).stdout.strip():
            raise DeployError("Port 8765 is already in use.")
        cert, key, ca = Path(args.cert), Path(args.key), Path(args.ca)
        for supplied in (cert, key, ca):
            if not system.path_exists(supplied):
                raise DeployError("A supplied TLS file does not exist.")
        _check_openssl(system, ["openssl", "x509", "-in", str(cert), "-noout", "-checkip", bind])
        _check_openssl(system, ["openssl", "verify", "-CAfile", str(ca), str(cert)])
        ca_constraints = system.run(
            ["openssl", "x509", "-in", str(ca), "-noout", "-ext", "basicConstraints"]
        )
        if ca_constraints.returncode or "CA:TRUE" not in ca_constraints.stdout:
            raise DeployError("The supplied client CA must have basicConstraints CA:TRUE.")
        cert_key = system.run(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
        private_key = system.run(["openssl", "pkey", "-in", str(key), "-pubout"])
        if cert_key.returncode or private_key.returncode or cert_key.stdout != private_key.stdout:
            raise DeployError("TLS certificate and private key do not match.")
        tls_dir = system.paths.etc / "tls"
        values.update(
            {
                "MCP_TLS_CERT_FILE": str(tls_dir / "server.crt"),
                "MCP_TLS_KEY_FILE": str(tls_dir / "server.key"),
                "MCP_ALLOWED_HOSTS": f"{_host(bind)}:8765",
            }
        )
    if not args.config or not args.uploads or not args.mariadb_dir:
        raise DeployError("ITFlow config, uploads and MariaDB directory paths are required.")
    for path in (args.config, args.uploads, args.mariadb_dir):
        if not system.path_exists(Path(path)):
            raise DeployError("An ITFlow isolation path does not exist (positive control failed).")
    if (
        not system.is_file(Path(args.config))
        or not system.is_dir(Path(args.uploads))
        or not system.is_dir(Path(args.mariadb_dir))
    ):
        raise DeployError("Isolation positive control expected config.php and two directories.")
    env_data = (
        "\n".join(f"{key}={value}" for key, value in sorted(values.items())) + "\n"
    ).encode()
    was_active = _service_active(system)
    isolation_prestart = (
        "/usr/bin/python3 -I /usr/local/lib/miautrix-itflow-mcp/check-isolation.py "
        f"{args.config} {args.uploads} {args.mariadb_dir}"
    )
    dropin = f"""[Service]
ExecStartPre=
ExecStartPre={isolation_prestart}
InaccessiblePaths={args.config} {args.uploads} {args.mariadb_dir} /run/mysqld
""".encode()
    old_files = [system.paths.etc / "deploy.env", system.paths.dropin]
    if exposed:
        old_files.extend(
            [
                system.paths.etc / "tls",
                system.paths.etc / "tls/server.crt",
                system.paths.etc / "tls/server.key",
                system.paths.etc / "tls/client-ca.pem",
            ]
        )
    old_state = system.snapshot(old_files)
    was_active = _service_active(system)

    def restore_configuration() -> None:
        system.restore_snapshot(old_state)
        system.run(["systemctl", "daemon-reload"])
        system.run(["systemctl", "start" if was_active else "stop", "miautrix-itflow-mcp.service"])

    actions = [
        Action(
            "save previous configuration and service state",
            lambda: None,
            restore_configuration,
            {"type": "snapshot", "state": old_state},
        ),
        _file_action(system, system.paths.etc / "deploy.env", env_data, 0o640),
        _file_action(system, system.paths.dropin, dropin, 0o644),
        Action(
            "verify unit and drop-in",
            lambda: _checked(
                system, ["systemd-analyze", "verify", str(system.paths.resolve(system.paths.unit))]
            ),
            lambda: None,
            {"type": "noop"},
        ),
        Action(
            "validate MCP configuration", lambda: _check_cli(system), lambda: None, {"type": "noop"}
        ),
        Action(
            "reload systemd",
            lambda: _checked(system, ["systemctl", "daemon-reload"]),
            lambda: None,
            {"type": "noop"},
        ),
    ]
    if exposed:
        tls_dir = system.paths.etc / "tls"
        tls_path = system.paths.resolve(tls_dir)
        tls_old = system.snapshot([tls_dir])
        tls_actions = [
            Action(
                "create TLS directory",
                lambda: tls_path.mkdir(parents=True, exist_ok=True, mode=0o755),
                lambda: system.restore_snapshot(tls_old),
                {"type": "snapshot", "state": tls_old},
            ),
            _file_action(
                system, tls_dir / "server.crt", system.read_external(Path(args.cert)), 0o644
            ),
            _file_action(
                system, tls_dir / "client-ca.pem", system.read_external(Path(args.ca)), 0o644
            ),
            _file_action(
                system, tls_dir / "server.key", system.read_external(Path(args.key)), 0o600
            ),
            _owner_action(
                system, tls_dir / "server.key", "miautrix-itflow-mcp", "miautrix-itflow-mcp", 0o600
            ),
        ]
        actions[3:3] = tls_actions
    if was_active:
        actions.append(_service_action(system, True, "restart"))
        health_env = _strict_env(system, system.paths.etc / "server.env") | values
        actions.append(
            Action(
                "health check", lambda: _health(system, health_env), lambda: None, {"type": "noop"}
            )
        )
    else:
        actions.append(
            Action("leave service stopped", lambda: None, lambda: None, {"type": "noop"})
        )
    if args.dry_run:
        Runner(system, system.paths.metadata / "interrupted.json").execute(
            "configure", actions, dry_run=True, release="current"
        )
        return
    Runner(system, system.paths.metadata / "interrupted.json").execute(
        "configure", actions, release="current"
    )
    sys.stdout.write("Configuration applied.\n")


def _check_cli(system: System) -> None:
    release = system.paths.resolve(system.paths.base / "current")
    executable = release / "venv/bin/miautrix-itflow-mcp"
    result = system.run(
        [
            "systemd-run",
            "--quiet",
            "--wait",
            "--pipe",
            "--collect",
            "--property=User=miautrix-itflow-mcp",
            "--property=Group=miautrix-itflow-mcp",
            "--property=EnvironmentFile=/etc/miautrix-itflow-mcp/server.env",
            "--property=EnvironmentFile=-/etc/miautrix-itflow-mcp/deploy.env",
            str(executable),
            "check",
        ]
    )
    if result.returncode:
        raise DeployError("MCP configuration check failed.")


def _upgrade(system: System, args: argparse.Namespace) -> None:
    _preflight(system, args, require_root=True)
    bundle = Path(args.bundle).resolve()
    _load_bundle(system, bundle)
    current_target = system.paths.resolve(system.paths.base / "current")
    if not current_target.is_symlink():
        raise DeployError("No current release to upgrade.")
    current = current_target.resolve(strict=True)
    releases_dir = system.paths.resolve(system.paths.base / "releases").resolve()
    if current.parent != releases_dir:
        raise DeployError("Current release resolves outside releases directory.")
    release_name = args.release or system.release_timestamp()
    _check_release_name(release_name)
    release_path = system.paths.base / "releases" / release_name
    env = _strict_env(system, system.paths.etc / "server.env")
    env.update(_strict_env(system, system.paths.etc / "deploy.env"))
    was_active = _service_active(system)
    db_path = Path(env.get("MCP_DB_PATH", str(system.paths.state / "state.sqlite3")))
    db_path = _database_path(system, db_path)
    schema = system.schema_version(current, db_path)
    backup = f"{release_name}.sqlite3"
    actions = _upgrade_actions(
        system,
        bundle,
        release_name,
        current,
        release_path,
        db_path,
        backup,
        schema,
        was_active,
        env,
    )
    if args.dry_run:
        Runner(system, system.paths.metadata / "interrupted.json").execute(
            "upgrade", actions, dry_run=True, release=release_name
        )
        return
    Runner(system, system.paths.metadata / "interrupted.json").execute(
        "upgrade", actions, release=release_name
    )
    _prune(system, keep=3)
    sys.stdout.write(f"Upgrade to {release_name} succeeded.\n")


def _upgrade_actions(
    system: System,
    bundle: Path,
    release_name: str,
    previous: Path,
    release: Path,
    database: Path,
    backup: str,
    old_schema: int | None,
    was_active: bool,
    env: Mapping[str, str],
) -> list[Action]:
    paths = system.paths
    wheels, requirements = _load_bundle(system, bundle)
    state = [
        paths.base / "current",
        paths.unit,
        paths.dropin,
        paths.metadata / "releases" / f"{release_name}.json",
    ]
    actions = [_snapshot_action(system, state)]
    if was_active:
        actions.append(_service_action(system, True, "stop"))

    backup_record: dict[str, object] = {"missing": True}

    def make_backup() -> None:
        backup_record.update(system.backup_database(previous, database, backup))

    def undo_backup() -> None:
        if not backup_record.get("missing"):
            system.delete_backup(previous, backup)

    actions.append(
        Action(
            "initialize database backup directory",
            lambda: system.initialize_backup_directory(previous),
            lambda: system.remove_empty_backup_directory(previous),
            {"type": "database-backup-directory"},
        )
    )
    actions.append(
        Action(
            "backup SQLite database",
            make_backup,
            undo_backup,
            {"type": "database-backup", "release": str(previous), "name": backup},
        )
    )
    release_dir = paths.resolve(release)

    def build() -> None:
        release_dir.mkdir(parents=True, exist_ok=False)
        if system.run(["python3", "-m", "venv", str(release_dir / "venv")]).returncode:
            raise DeployError("Could not create the release virtual environment.")
        pip = str(release_dir / "venv/bin/pip")
        if system.run(
            [
                pip,
                "install",
                "--no-index",
                "--find-links",
                str(bundle / "wheelhouse"),
                "--require-hashes",
                "--only-binary=:all:",
                "-r",
                str(requirements),
            ]
        ).returncode:
            raise DeployError("Offline requirements installation failed.")
        if system.run([pip, "install", "--no-index", "--no-deps", str(wheels[0])]).returncode:
            raise DeployError("Application wheel installation failed.")

    actions.append(
        Action(
            f"build release {release_name}",
            build,
            lambda: system.remove_tree(release),
            {"type": "remove", "path": str(release)},
        )
    )
    actions.append(
        _file_action(
            system,
            paths.database_helper,
            (bundle / "database_helper.py").read_bytes(),
            0o755,
        )
    )
    unit = _systemd_unit(release)
    actions.append(_file_action(system, paths.unit, unit, 0o644))
    actions.append(
        Action(
            "verify candidate unit",
            lambda: _checked(system, ["systemd-analyze", "verify", str(paths.resolve(paths.unit))]),
            lambda: None,
            {"type": "noop"},
        )
    )
    old_link = system.snapshot([paths.base / "current"])
    actions.append(
        Action(
            "activate release",
            lambda: system.symlink_swap(paths.base / "current", release),
            lambda: system.restore_snapshot(old_link),
            {"type": "snapshot", "state": old_link},
        )
    )
    metadata = {
        "previous": str(previous),
        "schema": old_schema,
        "backup": backup,
        "release": release_name,
    }

    def write_release_metadata() -> None:
        value = dict(metadata)
        if backup_record.get("missing"):
            value.update({"backup": None, "sha256": None, "schema": None})
        else:
            value["sha256"] = backup_record.get("sha256")
            value["schema"] = backup_record.get("schema")
        system.write_atomic(
            paths.metadata / "releases" / f"{release_name}.json",
            json.dumps(value).encode(),
            0o600,
        )

    actions.append(
        Action(
            "record release metadata",
            write_release_metadata,
            lambda: system.restore_snapshot(
                {str(paths.metadata / "releases" / f"{release_name}.json"): {"type": "missing"}}
            ),
            {"type": "noop"},
        )
    )
    actions.append(
        Action(
            "reload systemd",
            lambda: _checked(system, ["systemctl", "daemon-reload"]),
            lambda: None,
            {"type": "noop"},
        )
    )
    if was_active:
        actions.append(_service_action(system, True, "start"))
        actions.append(
            Action("health check", lambda: _health(system, env), lambda: None, {"type": "noop"})
        )
    else:
        actions.append(
            Action(
                "validate configuration while stopped",
                lambda: _check_cli(system),
                lambda: None,
                {"type": "noop"},
            )
        )
    return actions


def _prune(system: System, keep: int) -> None:
    releases_path = system.paths.base / "releases"
    releases = system.paths.resolve(releases_path)
    if not system.path_exists(releases):
        return
    current = system.resolve_link(system.paths.base / "current")
    current_release = system.paths.base / "current"
    directories = sorted(system.list_dirs(releases), key=system.modification_time, reverse=True)
    previous = current
    current_metadata = system.read(system.paths.metadata / "releases" / f"{current.name}.json")
    if current_metadata is not None:
        try:
            previous_name = json.loads(current_metadata).get("previous")
            if isinstance(previous_name, str):
                previous = releases / Path(previous_name).name
        except (TypeError, ValueError):
            pass
    retain = {current, previous, *directories[:keep]}
    for release in directories:
        if release not in retain:
            meta_path = system.paths.metadata / "releases" / f"{release.name}.json"
            raw_meta = system.read(meta_path)
            if raw_meta is not None:
                metadata = json.loads(raw_meta)
                backup_name = metadata.get("backup")
                backup_digest = metadata.get("sha256")
                if (backup_name is not None or backup_digest is not None) and (
                    not isinstance(backup_name, str)
                    or Path(backup_name).name != backup_name
                    or not isinstance(backup_digest, str)
                ):
                    raise DeployError("Unsafe backup identity in release metadata.")
                if isinstance(backup_name, str) and isinstance(backup_digest, str):
                    system.delete_backup(current_release, backup_name, backup_digest)
            system.remove_file(meta_path)
            system.remove_tree(system.paths.base / "releases" / release.name)


def _rollback_actions(
    system: System,
    current_release: Path,
    target: Path,
    database: Path,
    backup: str,
    backup_sha256: str,
    old_db: str,
    restore_db: bool,
    was_active: bool,
) -> list[Action]:
    paths = system.paths
    old_link = system.snapshot([paths.base / "current"])
    actions: list[Action] = [_snapshot_action(system, [paths.base / "current"])]
    if was_active:
        actions.append(_service_action(system, True, "stop"))
    if restore_db:
        preserved: dict[str, object] = {}
        actions.append(
            Action(
                "preserve current database",
                lambda: preserved.update(system.backup_database(current_release, database, old_db)),
                lambda: system.delete_backup(current_release, old_db),
                {"type": "database-backup", "release": str(current_release), "name": old_db},
            )
        )

        def restore_previous() -> None:
            system.restore_database(current_release, database, backup, backup_sha256)

        def restore_current() -> None:
            digest = str(preserved.get("sha256", ""))
            system.restore_database(current_release, database, old_db, digest)

        actions.append(
            Action(
                "restore matching database backup",
                restore_previous,
                restore_current,
                {"type": "database", "backup": old_db, "sha256": "", "database": str(database)},
            )
        )
    actions.append(
        Action(
            "activate previous release",
            lambda: system.symlink_swap(paths.base / "current", target),
            lambda: system.restore_snapshot(old_link),
            {"type": "snapshot", "state": old_link},
        )
    )
    actions.append(
        Action(
            "reload systemd",
            lambda: _checked(system, ["systemctl", "daemon-reload"]),
            lambda: None,
            {"type": "noop"},
        )
    )
    if was_active:
        actions.append(_service_action(system, True, "start"))
        env = _strict_env(system, paths.etc / "server.env")
        env.update(_strict_env(system, paths.etc / "deploy.env"))
        actions.append(
            Action("health check", lambda: _health(system, env), lambda: None, {"type": "noop"})
        )
    else:
        actions.append(
            Action(
                "validate configuration while stopped",
                lambda: _check_cli(system),
                lambda: None,
                {"type": "noop"},
            )
        )
    return actions


def _rollback(system: System, args: argparse.Namespace) -> None:
    _preflight(system, args, require_root=True)
    paths = system.paths
    current = paths.resolve(paths.base / "current").resolve(strict=True)
    if current.parent != paths.resolve(paths.base / "releases").resolve():
        raise DeployError("Current release resolves outside releases directory.")
    metadata_file = paths.resolve(paths.metadata / "releases" / f"{current.name}.json")
    if not metadata_file.is_file():
        raise DeployError("No previous-release metadata exists.")
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    target = _resolved_release(paths, system, Path(metadata["previous"]).name)
    database = paths.resolve(
        Path(
            _strict_env(system, paths.etc / "server.env").get(
                "MCP_DB_PATH", str(paths.state / "state.sqlite3")
            )
        )
    )
    backup = metadata.get("backup")
    backup_sha256 = metadata.get("sha256")
    old_schema = metadata.get("schema")
    current_schema = system.schema_version(current, database)
    if old_schema is None or backup is None or backup_sha256 is None:
        sys.stdout.write("Database is missing; rolling back without a database backup.\n")
        restore_db = False
    else:
        if not isinstance(backup, str) or Path(backup).name != backup:
            raise DeployError("Release metadata contains an unsafe backup name.")
        restore_db = current_schema != int(old_schema)
    if restore_db and not args.yes:
        raise DeployError(
            "Schema differs: rollback loses operations recorded since the matching backup "
            "and forgets their duplicate-protection keys; repeat with --yes after reviewing."
        )
    was_active = _service_active(system)
    old_db = f"before-rollback-{int(system.now())}.sqlite3"
    actions = _rollback_actions(
        system,
        current,
        target,
        database,
        backup,
        str(backup_sha256),
        old_db,
        restore_db,
        was_active,
    )
    if args.dry_run:
        Runner(system, paths.metadata / "interrupted.json").execute(
            "rollback", actions, dry_run=True, release=target.name
        )
        return
    Runner(system, paths.metadata / "interrupted.json").execute(
        "rollback", actions, release=target.name
    )


def _status(system: System) -> None:
    paths = system.paths
    current = paths.resolve(paths.base / "current")
    version = system.resolved(current).name if system.is_symlink(current) else "not installed"
    env = _strict_env(system, paths.etc / "deploy.env")
    marker = system.read(paths.metadata / "interrupted.json")
    interrupted = "no"
    if marker is not None:
        try:
            operation = str(json.loads(marker).get("operation", "unknown"))
            interrupted = f"yes ({operation})"
        except (ValueError, OSError):
            interrupted = "yes (invalid marker)"
    try:
        backups = (
            system.list_backups(paths.base / "releases" / version)
            if version != "not installed"
            else []
        )
    except DeployError:
        backups = []
    isolation = "configured" if paths.resolve(paths.dropin).is_file() else "not configured"
    sys.stdout.write(f"version: {version}\n")
    sys.stdout.write(f"service: {'active' if _service_active(system) else 'stopped'}\n")
    sys.stdout.write(f"mode: {'TLS/LAN' if env.get('MCP_TLS_CERT_FILE') else 'loopback'}\n")
    sys.stdout.write(f"address: {env.get('MCP_BIND', '127.0.0.1')}\n")
    sys.stdout.write(f"isolation: {isolation}\n")
    sys.stdout.write(f"last backup: {backups[0] if backups else 'none'}\n")
    sys.stdout.write(f"interrupted operation: {interrupted}\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcp_deploy.py")
    parser.add_argument(
        "--dry-run", action="store_true", help="print planned actions without changing anything"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install")
    install.add_argument("--bundle", type=Path, default=Path("deploy"))
    install.add_argument("--release")
    configure = sub.add_parser("configure")
    configure.add_argument("--bind")
    configure.add_argument("--allowed-sources")
    configure.add_argument("--cert")
    configure.add_argument("--key")
    configure.add_argument("--ca")
    configure.add_argument("--config", required=True)
    configure.add_argument("--uploads", required=True)
    configure.add_argument("--mariadb-dir", default="/run/mysqld")
    upgrade = sub.add_parser("upgrade")
    upgrade.add_argument("--bundle", type=Path, default=Path("deploy"))
    upgrade.add_argument("--release")
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--yes", action="store_true")
    sub.add_parser("clear-interrupted")
    sub.add_parser("status")
    sub.add_parser("check")
    return parser


def main(argv: Sequence[str] | None = None, *, system: System | None = None) -> int:
    args = _parser().parse_args(argv)
    active_system = system or System(Paths())
    try:
        if args.command == "install":
            _install(active_system, args)
        elif args.command == "configure":
            _configure(active_system, args)
        elif args.command == "upgrade":
            _upgrade(active_system, args)
        elif args.command == "rollback":
            _rollback(active_system, args)
        elif args.command == "clear-interrupted":
            if not active_system.is_root() and active_system.paths.root == Path("/"):
                raise DeployError("Run this operation as root.")
            active_system.remove_file(active_system.paths.metadata / "interrupted.json")
            sys.stdout.write("Interrupted marker cleared. Review the host state first.\n")
        elif args.command == "status":
            _status(active_system)
        elif args.command == "check":
            _check_cli(active_system)
            sys.stdout.write("Configuration is valid; this does not test ITFlow connectivity.\n")
        else:
            raise DeployError("Unsupported deployment command.")
    except KeyboardInterrupt as exc:
        raise DeployError("Deployment interrupted; rollback attempted.") from exc
    except (OSError, ValueError, DeployError) as exc:
        sys.stderr.write(f"mcp_deploy: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
