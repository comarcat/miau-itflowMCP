#!/usr/bin/env python3

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import ipaddress
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

BASE = Path("/opt/miautrix-itflow-mcp")
ETC = Path("/etc/miautrix-itflow-mcp")
STATE = Path("/var/lib/miautrix-itflow-mcp")
DEPLOY = Path("/var/lib/miautrix-itflow-mcp-deploy")
UNIT = Path("/etc/systemd/system/miautrix-itflow-mcp.service")
SERVICE = "miautrix-itflow-mcp.service"
USER = "miautrix-itflow-mcp"


class DeployError(RuntimeError):
    pass


@dataclass(frozen=True)
class Paths:
    base: Path = BASE
    etc: Path = ETC
    state: Path = STATE
    deploy: Path = DEPLOY
    unit: Path = UNIT


class System:
    def __init__(self, paths: Paths = Paths()) -> None:
        self.p = paths

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        timeout: int = 60,
        input_data: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            result = subprocess.run(  # noqa: S603 -- fixed argument arrays, shell parsing is disabled.
                list(argv), input=input_data, capture_output=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeployError(f"No se pudo ejecutar {argv[0]}: {exc}") from exc
        if check and result.returncode:
            detail = result.stderr.decode(errors="replace").strip()
            raise DeployError(f"Falló {argv[0]} ({result.returncode}): {detail}")
        return result

    def read(self, path: Path) -> bytes:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return b""

    def write(self, path: Path, data: bytes, mode: int = 0o644) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def replace_link(self, link: Path, target: Path) -> None:
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(f".{link.name}.{os.getpid()}.new")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target)
        os.replace(tmp, link)

    def copy_bundle(self, source: Path, dest: Path) -> None:
        shutil.copytree(source, dest, symlinks=False)

    def remove(self, path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists():
            shutil.rmtree(path)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        fcntl = cast(Any, importlib.import_module("fcntl"))

        self.p.deploy.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.mode(self.p.deploy, 0o700)
        lock_path = self.p.deploy / "deploy.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            self.mode(lock_path, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def marker(self) -> Path:
        return self.p.deploy / "interrupted.json"

    def mark(self, operation: str) -> None:
        self.write(self.marker(), f"{operation} {self.now()}\n".encode(), 0o600)

    def clear_marker(self) -> None:
        self.remove(self.marker())

    def mode(self, path: Path, value: int) -> None:
        if stat.S_IMODE(path.stat().st_mode) != value:
            os.chmod(path, value)

    def user_exists(self) -> bool:
        return self.run(["getent", "passwd", USER], check=False).returncode == 0

    def machine(self) -> str:
        return platform.machine()

    def root(self) -> bool:
        return int(getattr(os, "geteuid", lambda: -1)()) == 0

    def now(self) -> int:
        return int(time.time())

    def active(self) -> bool:
        return self.run(["systemctl", "is-active", "--quiet", SERVICE], check=False).returncode == 0

    def health(self, env_file: Path | None = None) -> None:
        env = parse_env(self.read(env_file)) if env_file else {}
        host = env.get("MCP_BIND", "127.0.0.1")
        port = env.get("MCP_PORT", "8765")
        tls = bool(env.get("MCP_TLS_CERT_FILE"))
        url = (
            f"{'https' if tls else 'http'}://{f'[{host}]' if ':' in host else host}:{port}/healthz"
        )
        args = ["curl", "--fail", "--silent", "--max-time", "2"]
        if tls:
            ca = Path(env.get("MCP_TLS_CA_FILE", ""))
            if not ca.is_file():
                raise DeployError("Falta la CA configurada para comprobar TLS.")
            args += ["--cacert", str(ca)]
        args.append(url)
        until = time.monotonic() + 30
        while time.monotonic() < until:
            if self.active() and self.run(args, check=False, timeout=3).returncode == 0:
                return
            time.sleep(1)
        raise DeployError("El servicio no se estabilizó o /healthz no respondió en 30 s.")


def parse_env(raw: bytes) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in raw.decode().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if (
            not sep
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key)
            or any(c in value for c in "'\"`$\\")
        ):
            raise DeployError("Archivo de entorno inválido.")
        values[key] = value
    return values


def verify_bundle(directory: Path) -> str:
    checksum = directory / "SHA256SUMS"
    if not checksum.is_file() or not checksum.read_text().strip():
        raise DeployError("SHA256SUMS falta o está vacío.")
    listed: set[str] = set()
    for line in checksum.read_text().splitlines():
        digest, sep, name = line.partition("  ")
        if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or Path(name).name != name:
            raise DeployError("SHA256SUMS tiene una línea inválida.")
        item = directory / name
        if (
            name in listed
            or not item.is_file()
            or hashlib.sha256(item.read_bytes()).hexdigest() != digest
        ):
            raise DeployError(f"Checksum ausente o incorrecto: {name}.")
        listed.add(name)
    actual = {p.name for p in directory.iterdir() if p.is_file() and p.name != "SHA256SUMS"}
    actual |= {f"wheelhouse/{p.name}" for p in (directory / "wheelhouse").glob("*.whl")}
    if listed != actual:
        raise DeployError("El bundle contiene archivos omitidos o no listados.")
    return hashlib.sha256(checksum.read_bytes()).hexdigest()[:16]


def release_name(bundle: Path, digest: str) -> str:
    target = (bundle / "TARGET").read_text()
    if "python=3.13" not in target or "architecture=" not in target:
        raise DeployError("TARGET no declara Python 3.13 y arquitectura.")
    arch = next(
        (x.split("=", 1)[1] for x in target.splitlines() if x.startswith("architecture=")), ""
    )
    if arch not in {"x86_64", "aarch64"} or System().machine() not in {
        arch,
        "aarch64" if arch == "aarch64" else "x86_64",
    }:
        raise DeployError("La arquitectura del bundle no coincide con el servidor.")
    return f"release-{digest}"


def activate(system: System, release: Path) -> None:
    if not release.is_dir() or release.parent != system.p.base / "releases":
        raise DeployError("La versión no existe dentro del directorio releases.")
    system.run(["systemctl", "stop", SERVICE], check=False)
    system.replace_link(system.p.base / "current", release)
    system.write(system.p.unit, system.read(release / "unit.service"))
    system.run(["systemd-analyze", "verify", str(system.p.unit)])
    system.run(["systemctl", "daemon-reload"])
    system.run(["systemctl", "start", SERVICE])
    system.health(system.p.etc / "network.env")


def preflight(system: System) -> None:
    system.run(["python3", "-c", "import sys; assert sys.version_info >= (3, 13)"])
    system.run(
        [
            "python3",
            "-c",
            "import platform; assert platform.freedesktop_os_release()['VERSION_ID']=='13'",
        ]
    )
    for argv in (
        ["python3", "-m", "venv", "--help"],
        ["sqlite3", "--version"],
        ["curl", "--version"],
        ["systemd-analyze", "--version"],
        ["systemd-run", "--version"],
        ["flock", "--version"],
    ):
        system.run(argv)
    result = system.run(
        [
            "systemd-run",
            "--wait",
            "--collect",
            "--property=PrivateTmp=yes",
            "--property=ProtectSystem=strict",
            "/bin/true",
        ],
        check=False,
    )
    if result.returncode:
        raise DeployError(
            "systemd no permite el aislamiento; habilite nesting en Proxmox y vuelva a probar."
        )


def require_root(system: System) -> None:
    if not system.root():
        raise DeployError("Ejecute este comando con sudo.")


def install(system: System, bundle: Path) -> None:
    require_root(system)
    digest = verify_bundle(bundle)
    release = release_name(bundle, digest)
    dest = system.p.base / "releases" / release
    if not system.user_exists():
        system.run(
            [
                "useradd",
                "--system",
                "--home-dir",
                str(system.p.state),
                "--shell",
                "/usr/sbin/nologin",
                USER,
            ]
        )
    for path, mode in (
        (system.p.base / "releases", 0o755),
        (system.p.etc, 0o750),
        (system.p.state, 0o700),
        (system.p.deploy, 0o700),
    ):
        path.mkdir(parents=True, exist_ok=True)
        system.mode(path, mode)
    if dest.exists():
        if (dest / "DIGEST").read_text().strip() != digest:
            raise DeployError("El nombre de versión ya existe con otro contenido.")
    else:
        temp = Path(tempfile.mkdtemp(prefix=".building-", dir=dest.parent))
        try:
            system.copy_bundle(bundle, temp / "bundle")
            payload = temp / "bundle"
            for name in ("check-isolation.py", "database_helper.py", "unit.service"):
                if not (payload / name).is_file():
                    raise DeployError(f"Bundle incompleto: {name}.")
            system.run(["python3", "-m", "venv", str(temp / "venv")])
            system.run(
                [
                    str(temp / "venv/bin/pip"),
                    "install",
                    "--no-index",
                    "--find-links",
                    str(payload / "wheelhouse"),
                    "--require-hashes",
                    "--only-binary=:all:",
                    "-r",
                    str(payload / "requirements.txt"),
                ]
            )
            wheel = next(payload.glob("miautrix_itflow_mcp-*.whl"), None)
            if wheel is None:
                raise DeployError("Falta el wheel del MCP.")
            system.run(
                [str(temp / "venv/bin/pip"), "install", "--no-index", "--no-deps", str(wheel)]
            )
            for name in ("check-isolation.py", "database_helper.py", "unit.service", "TARGET"):
                shutil.copy2(payload / name, temp / name)
            (temp / "DIGEST").write_text(digest + "\n")
            temp.rename(dest)
        except BaseException:
            system.remove(temp)
            raise
    if not (system.p.etc / "server.env").exists():
        system.write(system.p.etc / "server.env", system.read(bundle / "server.env.example"), 0o600)
    if not (system.p.etc / "network.env").exists():
        system.write(system.p.etc / "network.env", b"MCP_BIND=127.0.0.1\nMCP_PORT=8765\n", 0o600)
    if not (system.p.base / "current").exists():
        system.replace_link(system.p.base / "current", dest)
        system.write(system.p.unit, system.read(dest / "unit.service"))
        system.run(["systemd-analyze", "verify", str(system.p.unit)])
        system.run(["systemctl", "daemon-reload"])
    sys.stdout.write(f"Instalación preparada en {dest}. Revise la configuración y ejecute start.\n")


def set_network(system: System, args: argparse.Namespace) -> None:
    require_root(system)
    was_active = system.active()
    path = system.p.etc / "network.env"
    old = system.read(path)
    if args.loopback:
        values = {"MCP_BIND": "127.0.0.1", "MCP_PORT": "8765"}
    else:
        address = ipaddress.ip_address(args.bind)
        sources = args.allowed_sources
        if not address.is_private or not sources:
            raise DeployError("Indique IP privada y MCP_ALLOWED_SOURCES.")
        values = {
            "MCP_BIND": str(address),
            "MCP_PORT": "8765",
            "MCP_ALLOWED_SOURCES": sources,
            "MCP_TLS_CERT_FILE": args.cert,
            "MCP_TLS_KEY_FILE": args.key,
            "MCP_TLS_CA_FILE": args.ca,
        }
        if not all((args.cert, args.key, args.ca)):
            raise DeployError("TLS exige certificado de servidor, clave y CA.")
    content = ("".join(f"{k}={v}\n" for k, v in values.items())).encode()
    try:
        system.write(path, content, 0o600)
        system.run([str(system.p.base / "current/venv/bin/miautrix-itflow-mcp"), "check"])
        if was_active:
            system.run(["systemctl", "restart", SERVICE])
            system.health(path)
    except BaseException:
        system.write(path, old, 0o600)
        if was_active:
            system.run(["systemctl", "restart", SERVICE], check=False)
        raise


def upgrade(system: System, bundle: Path) -> None:
    require_root(system)
    was_active = system.active()
    current = (system.p.base / "current").resolve()
    install(system, bundle)
    latest = max((system.p.base / "releases").iterdir(), key=lambda p: p.stat().st_mtime)
    backup(system, current)
    try:
        activate(system, latest)
        if not was_active:
            system.run(["systemctl", "stop", SERVICE])
    except BaseException:
        activate(system, current)
        if not was_active:
            system.run(["systemctl", "stop", SERVICE], check=False)
        raise


def backup(system: System, release: Path | None = None) -> Path:
    name = f"database-{system.now()}.sqlite3"
    selected = release or (system.p.base / "current").resolve()
    helper = selected / "database_helper.py"
    db = parse_env(system.read(system.p.etc / "server.env")).get(
        "MCP_DB_PATH", str(system.p.state / "operations.sqlite3")
    )
    system.run(
        [
            "runuser",
            "-u",
            USER,
            "--",
            str(selected / "venv/bin/python"),
            "-I",
            str(helper),
            "backup",
            "--state-dir",
            str(system.p.state),
            "--database",
            db,
            "--name",
            name,
        ]
    )
    copies = sorted(
        (system.p.state / "backups").glob("database-*.sqlite3"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for extra in copies[14:]:
        system.remove(extra)
    return system.p.state / "backups" / name


def rollback(system: System, yes: bool) -> None:
    require_root(system)
    releases = sorted(
        (system.p.base / "releases").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True
    )
    current = (system.p.base / "current").resolve()
    previous = next((p for p in releases if p != current), None)
    if previous is None:
        raise DeployError("No hay versión anterior.")
    sys.stdout.write("La restauración puede perder operaciones nuevas y sus claves de duplicado.\n")
    if not yes:
        raise DeployError("Revise el aviso y repita con --yes.")
    activate(system, previous)


def status(system: System) -> None:
    current = system.p.base / "current"
    pid = (
        system.run(["systemctl", "show", "--property=MainPID", "--value", SERVICE], check=False)
        .stdout.decode()
        .strip()
    )
    running = "desconocido"
    if pid.isdigit() and int(pid):
        running = system.run(["readlink", f"/proc/{pid}/exe"], check=False).stdout.decode().strip()
    sys.stdout.write(f"service={'active' if system.active() else 'stopped'}\n")
    sys.stdout.write(
        f"release={current.resolve() if current.exists() else 'none'}\nprocess={running}\n"
    )
    marker = system.read(system.marker())
    sys.stdout.write(f"interrupted={marker.decode().strip() if marker else 'no'}\n")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="mcp_deploy.py")
    root.add_argument("--dry-run", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("preflight", "start", "backup", "status", "check", "clear-interrupted"):
        commands.add_parser(name)
    p = commands.add_parser("install")
    p.add_argument("--bundle", type=Path, required=True)
    p = commands.add_parser("upgrade")
    p.add_argument("--bundle", type=Path, required=True)
    p = commands.add_parser("rollback")
    p.add_argument("--yes", action="store_true")
    p = commands.add_parser("uninstall")
    p.add_argument("--yes", action="store_true")
    p = commands.add_parser("set-network")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loopback", action="store_true")
    mode.add_argument("--bind")
    p.add_argument("--allowed-sources")
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--ca")
    return root


def main(argv: Sequence[str] | None = None) -> int:
    os.umask(0o022)
    args = parser().parse_args(argv)
    system = System()
    if args.dry_run:
        sys.stdout.write(f"Sin cambios: se ejecutaría {args.command}.\n")
        return 0
    try:
        mutating = args.command in {
            "install",
            "upgrade",
            "rollback",
            "set-network",
            "start",
            "backup",
            "uninstall",
        }
        if args.command == "clear-interrupted":
            require_root(system)
            with system.lock():
                system.clear_marker()
            return 0
        if mutating:
            require_root(system)
            preflight(system)
        with system.lock() if mutating else contextlib.nullcontext():
            if args.command == "install":
                digest = verify_bundle(args.bundle)
                rel = system.p.base / "releases" / f"release-{digest}"
                if (
                    rel.is_dir()
                    and (rel / "DIGEST").read_text().strip() == digest
                    and (system.p.base / "current").is_symlink()
                    and (system.p.base / "current").resolve() == rel
                    and system.p.unit.read_bytes() == (rel / "unit.service").read_bytes()
                    and (system.p.etc / "server.env").is_file()
                    and (system.p.etc / "network.env").is_file()
                ):
                    sys.stdout.write(f"Instalación existente sin cambios: {rel}.\n")
                    return 0
            if mutating:
                marker = system.marker()
                if marker.exists():
                    raise DeployError(
                        "Operación interrumpida; revise status y ejecute clear-interrupted."
                    )
                system.mark(args.command)
            try:
                if args.command == "preflight":
                    preflight(system)
                elif args.command == "install":
                    install(system, args.bundle)
                elif args.command == "upgrade":
                    upgrade(system, args.bundle)
                elif args.command == "set-network":
                    set_network(system, args)
                elif args.command == "rollback":
                    rollback(system, args.yes)
                elif args.command == "status":
                    status(system)
                elif args.command == "backup":
                    sys.stdout.write(f"{backup(system)}\n")
                elif args.command == "check":
                    system.run(
                        [str(system.p.base / "current/venv/bin/miautrix-itflow-mcp"), "check"]
                    )
                elif args.command == "start":
                    preflight(system)
                    system.run(
                        [str(system.p.base / "current/venv/bin/miautrix-itflow-mcp"), "check"]
                    )
                    system.run(["systemctl", "start", SERVICE])
                    system.health(system.p.etc / "network.env")
                    system.run(["systemctl", "enable", SERVICE])
                elif args.command == "uninstall":
                    if not args.yes:
                        raise DeployError("Repita con --yes tras revisar el runbook.")
                    system.run(["systemctl", "disable", "--now", SERVICE], check=False)
                    system.remove(system.p.unit)
                    system.run(["systemctl", "daemon-reload"])
                    system.remove(system.p.base)
                    system.run(["userdel", USER], check=False)
                    sys.stdout.write(
                        f"Conserve {system.p.etc}, {system.p.state} y {system.p.deploy}.\n"
                    )
                if mutating:
                    system.clear_marker()
            except BaseException:
                raise
        return 0
    except (DeployError, OSError, ValueError, KeyboardInterrupt) as exc:
        sys.stderr.write(f"mcp_deploy: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
