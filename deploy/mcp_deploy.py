#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import contextlib
import datetime
import hashlib
import importlib
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

BASE = Path("/opt/miautrix-itflow-mcp")
ETC = Path("/etc/miautrix-itflow-mcp")
STATE = Path("/var/lib/miautrix-itflow-mcp")
DEPLOY = Path("/var/lib/miautrix-itflow-mcp-deploy")
UNIT = Path("/etc/systemd/system/miautrix-itflow-mcp.service")
ISOLATION = Path("/usr/local/lib/miautrix-itflow-mcp/check-isolation.py")
TLS_KEY = ETC / "tls/current/server-key.pem"
PUBLIC_HOST = "mcp-flow.miautrix.tech"
SERVICE = "miautrix-itflow-mcp.service"
USER = "miautrix-itflow-mcp"


class DeployError(RuntimeError):
    pass


class BootGuardDenied(DeployError):
    """The on-disk release, unit, and database schema do not agree."""


@dataclass(frozen=True)
class Paths:
    base: Path = BASE
    etc: Path = ETC
    state: Path = STATE
    deploy: Path = DEPLOY
    unit: Path = UNIT
    isolation: Path = ISOLATION

    @property
    def tls_root(self) -> Path:
        return self.etc / "tls"

    @property
    def tls_current(self) -> Path:
        return self.tls_root / "current"

    @property
    def tls_chain(self) -> Path:
        return self.tls_current / "fullchain.pem"

    @property
    def tls_key(self) -> Path:
        return self.tls_current / "server-key.pem"


class System:
    def __init__(self, paths: Paths = Paths()) -> None:
        self.p = paths
        self.recovered_was_active: bool | None = None

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        timeout: int = 60,
        input_data: bytes | None = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            result = subprocess.run(  # noqa: S603 -- fixed argument arrays, shell parsing is disabled.
                list(argv),
                input=input_data,
                capture_output=True,
                timeout=timeout,
                check=False,
                env=dict(env) if env is not None else None,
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
            self.fsync_dir(path.parent)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def replace_link(self, link: Path, target: Path) -> None:
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(f".{link.name}.{os.getpid()}.new")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target)
        os.replace(tmp, link)
        self.fsync_dir(link.parent)

    @staticmethod
    def fsync_dir(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def copy_bundle(self, source: Path, dest: Path) -> None:
        shutil.copytree(source, dest, symlinks=False)

    def stabilize_venv_scripts(self, venv: Path) -> None:
        temporary_prefix = f"#!{venv}/bin/".encode()
        stable_prefix = f"#!{self.p.base}/current/venv/bin/".encode()
        for script in venv.joinpath("bin").iterdir():
            if script.is_symlink() or not script.is_file():
                continue
            content = self.read(script)
            if content.startswith(temporary_prefix):
                mode = stat.S_IMODE(script.stat().st_mode)
                self.write(script, content.replace(temporary_prefix, stable_prefix, 1), mode)

    def remove(self, path: Path) -> None:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.exists():
            shutil.rmtree(path)

    @staticmethod
    def secure_remove_key(path: Path) -> None:
        """Overwrite a key through its opened inode, then unlink via the same directory."""
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        directory_fd = os.open(path.parent, flags)
        try:
            try:
                key_fd = os.open(
                    path.name,
                    os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_fd,
                )
            except FileNotFoundError:
                return
            try:
                info = os.fstat(key_fd)
                if not stat.S_ISREG(info.st_mode):
                    raise DeployError("No se eliminó una clave TLS que no era un archivo regular.")
                offset = 0
                zeroes = b"\0" * 65536
                while offset < info.st_size:
                    chunk = zeroes[: min(len(zeroes), info.st_size - offset)]
                    if hasattr(os, "pwrite"):
                        written = os.pwrite(key_fd, chunk, offset)
                    else:
                        os.lseek(key_fd, offset, os.SEEK_SET)
                        written = os.write(key_fd, chunk)
                    if written <= 0:
                        raise OSError("short key overwrite")
                    offset += written
                os.fsync(key_fd)
            finally:
                os.close(key_fd)
            os.unlink(path.name, dir_fd=directory_fd)
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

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

    def guard_marker(self) -> Path:
        return self.p.etc / "operation-interrupted"

    def mark(
        self,
        operation: str,
        *,
        desired: str | None = None,
        previous: str | None = None,
        was_active: bool = False,
        phase: str = "prepared",
        backup: dict[str, object] | None = None,
    ) -> None:
        record = {
            "operation": operation,
            "desired": desired,
            "previous": previous,
            "was_active": was_active,
            "phase": phase,
            "backup": backup,
            "updated_at": self.now(),
        }
        self.write(self.guard_marker(), b"interrupted\n", 0o644)
        self.write(self.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600)

    def operation_record(self) -> dict[str, object] | None:
        raw = self.read(self.marker())
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DeployError(
                "El registro de interrupción está dañado; no lo borre. Revise una snapshot."
            ) from exc
        if not isinstance(value, dict) or not isinstance(value.get("operation"), str):
            raise DeployError("El registro de interrupción no es válido; no lo borre.")
        return value

    def clear_marker(self) -> None:
        self.remove(self.marker())
        self.remove(self.guard_marker())

    def mode(self, path: Path, value: int) -> None:
        if stat.S_IMODE(path.stat().st_mode) != value:
            os.chmod(path, value)

    def user_exists(self) -> bool:
        return self.run(["getent", "passwd", USER], check=False).returncode == 0

    def owner(self, path: Path, user: str = USER, group: str = USER) -> None:
        self.run(["chown", f"{user}:{group}", str(path)])

    def machine(self) -> str:
        return platform.machine()

    def root(self) -> bool:
        return int(getattr(os, "geteuid", lambda: -1)()) == 0

    def now(self) -> int:
        return int(time.time())

    def active(self) -> bool:
        return self.run(["systemctl", "is-active", "--quiet", SERVICE], check=False).returncode == 0

    def stop_and_drain(self, database: str) -> None:
        pid_text = (
            self.run(["systemctl", "show", "--property=MainPID", "--value", SERVICE], check=False)
            .stdout.decode()
            .strip()
        )
        pid = int(pid_text) if pid_text.isdigit() else 0
        self.run(["systemctl", "stop", SERVICE])
        deadline = time.monotonic() + 45
        while pid and time.monotonic() < deadline:
            if self.run(["kill", "-0", str(pid)], check=False).returncode:
                break
            time.sleep(0.1)
        if pid and self.run(["kill", "-0", str(pid)], check=False).returncode == 0:
            raise DeployError(f"El proceso MCP {pid} no terminó tras detener el servicio.")
        # Check the exact MainPID that systemd stopped; test observers may also
        # open the database, and must not be mistaken for the serving process.
        script = (
            "import os,sys\n"
            "pid=sys.argv[1]; database=sys.argv[2]\n"
            "try: descriptors=os.scandir('/proc/'+pid+'/fd')\n"
            "except FileNotFoundError: print('stopped'); raise SystemExit(0)\n"
            "except PermissionError: raise SystemExit(2)\n"
            "targets={os.path.realpath(database+s) for s in ('','-wal','-shm')}\n"
            "found=[]\n"
            "with descriptors:\n"
            " for descriptor in descriptors:\n"
            "  path='/proc/'+pid+'/fd/'+descriptor.name\n"
            "  try: target=os.path.realpath(path)\n"
            "  except OSError: continue\n"
            "  if target in targets: found.append(descriptor.name)\n"
            "print('\\n'.join(found) if found else 'stopped')"
        )
        fd_check = self.run(["python3", "-c", script, str(pid), database], check=False)
        open_fds = fd_check.stdout.decode().strip()
        if fd_check.returncode or (open_fds and open_fds != "stopped"):
            raise DeployError(f"La base SQLite aún está abierta por: {open_fds}.")

    def health(self, env_file: Path | None = None) -> None:
        env = parse_env(self.read(env_file)) if env_file else {}
        bind = env.get("MCP_BIND", "127.0.0.1")
        port = env.get("MCP_PORT", "8765")
        tls = bool(env.get("MCP_TLS_CERT_FILE"))
        host = bind
        allowed_hosts = env.get("MCP_ALLOWED_HOSTS", "")
        if tls and allowed_hosts:
            host_spec = allowed_hosts.split(",", maxsplit=1)[0].strip()
            host = host_spec.rsplit(":", maxsplit=1)[0]
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
        url = (
            f"{'https' if tls else 'http'}://{f'[{host}]' if ':' in host else host}:{port}/healthz"
        )
        args = ["curl", "--fail", "--silent", "--max-time", "2"]
        args.append("--show-error")
        if tls:
            certificate = env.get("MCP_TLS_CERT_FILE")
            if not certificate:
                raise DeployError("Falta el certificado configurado para comprobar HTTPS.")
            expiry, days = certificate_expiry(self, Path(certificate))
            if days < 0:
                raise DeployError(f"El certificado TLS expiró {expiry.isoformat()}.")
            try:
                ipaddress.ip_address(host)
                check = ["openssl", "x509", "-in", certificate, "-noout", "-checkip", host]
            except ValueError:
                check = ["openssl", "x509", "-in", certificate, "-noout", "-checkhost", host]
            if self.run(check, check=False).returncode:
                raise DeployError("El certificado TLS instalado no cubre el host de health.")
            # Trust the configured certificate for this local probe. This still
            # checks its validity period and hostname; the key pin alone did not.
            args.extend(["--cacert", certificate])
        if host != bind:
            resolve_address = f"[{bind}]" if ":" in bind else bind
            args.extend(["--resolve", f"{host}:{port}:{resolve_address}"])
        args.append(url)
        until = time.monotonic() + 30
        last_error = "sin respuesta de /healthz"
        while time.monotonic() < until:
            if self.active():
                result = self.run(args, check=False, timeout=3)
                if result.returncode == 0:
                    return
                last_error = result.stderr.decode(errors="replace").strip() or last_error
            time.sleep(1)
        raise DeployError(
            f"El servicio no se estabilizó o /healthz no respondió en 30 s: {last_error}"
        )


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


def ensure_secret_key(server_env: bytes) -> tuple[bytes, bool]:
    """Preserve a valid configured key or add a new random 32-byte base64 key."""
    values = parse_env(server_env)
    existing = values.get("MCP_SECRET_KEY")
    if existing:
        try:
            decoded = base64.b64decode(existing, validate=True)
        except (ValueError, base64.binascii.Error):
            raise DeployError("MCP_SECRET_KEY está configurada pero no es válida.") from None
        if len(decoded) != 32:
            raise DeployError("MCP_SECRET_KEY está configurada pero no es válida.")
        return server_env, False
    key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    suffix = b"" if not server_env or server_env.endswith(b"\n") else b"\n"
    return server_env + suffix + f"MCP_SECRET_KEY={key}\n".encode("ascii"), True


def comment_database_owned_itflow_values(system: System) -> None:
    """Retain the original seeds while marking URL and Host as SQLite-managed."""
    path = system.p.etc / "server.env"
    original = system.read(path)
    updated: list[bytes] = []
    changed = False
    for line in original.splitlines(keepends=True):
        content = line.rstrip(b"\r\n")
        ending = line[len(content) :]
        stripped = content.lstrip()
        for variable in (b"ITFLOW_BASE_URL", b"ITFLOW_HOST_HEADER"):
            if stripped.startswith(variable + b"="):
                content = b"# MCP 1.5: active value is in SQLite; retained seed: " + stripped
                changed = True
                break
        updated.append(content + ending)
    if changed:
        system.write(path, b"".join(updated), 0o600)


def migrate_legacy_configuration(system: System, release: Path) -> None:
    """Import and verify legacy identities and key before the 1.5 release starts."""
    env_path = system.p.etc / "server.env"
    network_path = system.p.etc / "network.env"
    server_env, generated = ensure_secret_key(system.read(env_path))
    if generated or server_env != system.read(env_path):
        system.write(env_path, server_env, 0o600)
    environment = parse_env(server_env)
    environment.update(parse_env(system.read(network_path)))
    identity_path = environment.get("MCP_IDENTITIES_FILE")
    api_key_path = environment.get("ITFLOW_API_KEY_FILE")
    if not identity_path or not api_key_path:
        raise DeployError("La migración 1.5 requiere MCP_IDENTITIES_FILE e ITFLOW_API_KEY_FILE.")
    environment["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    script = "\n".join(
        (
            "import asyncio, os, sys",
            "from pathlib import Path",
            "from miautrix_itflow_mcp.config import load_settings",
            "from miautrix_itflow_mcp.storage import Database",
            "from miautrix_itflow_mcp.storage.admin import AdminStorage",
            "from miautrix_itflow_mcp.storage.admin import secret_key_from_environment",
            "async def migrate():",
            "    env = dict(os.environ)",
            "    database = Database(env['MCP_DB_PATH'])",
            "    await database.start()",
            "    try:",
            "        state = await database.admin_read(lambda db: db.execute("
            '"SELECT key FROM mcp_settings WHERE key IN ('
            "'legacy_import_complete','legacy_import_staged') ORDER BY CASE key "
            "WHEN 'legacy_import_complete' THEN 0 ELSE 1 END LIMIT 1\").fetchone())",
            "        admin = AdminStorage(database, secret_key_from_environment("
            "env.get('MCP_SECRET_KEY'))) ",
            "        identities = Path(env['MCP_IDENTITIES_FILE'])",
            "        api_key = Path(env['ITFLOW_API_KEY_FILE'])",
            "        if state is not None and state[0] == 'legacy_import_staged':",
            "            await admin.resume_import(identities, api_key)",
            "        elif state is None:",
            "            settings = load_settings(env)",
            "            await admin.import_legacy(settings, identities, api_key)",
            "    finally:",
            "        await database.close()",
            "try:",
            "    asyncio.run(migrate())",
            "except BaseException:",
            "    sys.stderr.write('Legacy configuration migration failed.\\n')",
            "    raise SystemExit(1)",
        )
    )
    system.run(
        [
            "runuser",
            "--preserve-environment",
            "-u",
            USER,
            "--",
            str(release / "venv/bin/python"),
            "-I",
            "-c",
            script,
        ],
        env=environment,
        timeout=120,
    )
    comment_database_owned_itflow_values(system)


def verify_bundle(directory: Path) -> str:
    checksum = directory / "SHA256SUMS"
    if not checksum.is_file() or not checksum.read_text().strip():
        raise DeployError("SHA256SUMS falta o está vacío.")
    listed: set[str] = set()
    for line in checksum.read_text().splitlines():
        digest = line[:64]
        suffix = line[64:]
        name = suffix[2:] if suffix.startswith(("  ", " *")) else ""
        relative = Path(name)
        if (
            not name
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or relative.is_absolute()
            or ".." in relative.parts
            or relative.as_posix() != name
        ):
            raise DeployError("SHA256SUMS tiene una línea inválida.")
        item = directory / relative
        if (
            name in listed
            or item.is_symlink()
            or not item.is_file()
            or hashlib.sha256(item.read_bytes()).hexdigest() != digest
        ):
            raise DeployError(f"Checksum ausente o incorrecto: {name}.")
        listed.add(name)
    actual = {
        p.relative_to(directory).as_posix()
        for p in directory.rglob("*")
        if p.is_file() and p != checksum
    }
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


def bundle_schema(bundle: Path) -> int:
    wheels = list(bundle.glob("miautrix_itflow_mcp-*.whl"))
    if wheels:
        if len(wheels) != 1:
            raise DeployError("El bundle no contiene un único wheel de la aplicación.")
        with zipfile.ZipFile(wheels[0]) as archive:
            names = archive.namelist()
    else:
        package = bundle / "venv/lib"
        names = [
            path.as_posix().split("/site-packages/", maxsplit=1)[1]
            for path in package.glob(
                "python*/site-packages/miautrix_itflow_mcp/storage/migrations/*.sql"
            )
        ]
    versions = [
        int(Path(name).name[:3])
        for name in names
        if re.fullmatch(r"miautrix_itflow_mcp/storage/migrations/[0-9]{3}_[^/]+\.sql", name)
    ]
    if not versions:
        raise DeployError("El bundle no declara un esquema de base de datos.")
    return max(versions)


def migrate_database(system: System, release: Path) -> None:
    """Apply this release's SQLite migrations before its guarded service start."""
    migration = "\n".join(
        (
            "import asyncio, sys",
            "from miautrix_itflow_mcp.storage.database import Database",
            "async def migrate():",
            "    database = Database(sys.argv[1])",
            "    await database.start()",
            "    await database.close()",
            "asyncio.run(migrate())",
        )
    )
    system.run(
        [
            "runuser",
            "-u",
            USER,
            "--",
            str(release / "venv/bin/python"),
            "-I",
            "-c",
            migration,
            database_path(system),
        ]
    )
    schema = database_helper(system, release, "schema", database_path(system)).get("schema")
    if schema != bundle_schema(release):
        raise DeployError("La base de datos no llegó al esquema esperado por la versión enlazada.")


def activate(system: System, release: Path, *, start: bool = True) -> None:
    if not release.is_dir() or release.parent != system.p.base / "releases":
        raise DeployError("La versión no existe dentro del directorio releases.")
    record = system.operation_record()
    if record is not None:
        record.update({"phase": "stopping", "updated_at": system.now()})
        system.write(system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600)
    reset_failed_if_needed(system)
    system.stop_and_drain(database_path(system))
    system.replace_link(system.p.base / "current", release)
    if record is not None:
        record.update({"phase": "link-switched", "updated_at": system.now()})
        system.write(system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600)
    system.write(system.p.isolation, system.read(release / "check-isolation.py"), 0o755)
    rendered_unit = release_unit(system, release)
    system.write(system.p.unit, rendered_unit)
    record_unit_digest(system, release, rendered_unit)
    if record is not None:
        record.update({"phase": "unit-written", "updated_at": system.now()})
        system.write(system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600)
    system.run(["systemd-analyze", "verify", str(system.p.unit)])
    system.run(["systemctl", "daemon-reload"])
    if record is not None:
        record.update({"phase": "reloaded", "updated_at": system.now()})
        system.write(system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600)
    if not start:
        return
    try:
        migrate_database(system, release)
        if bundle_schema(release) >= 5:
            migrate_legacy_configuration(system, release)
        if record is not None:
            record.update({"phase": "service-starting", "updated_at": system.now()})
            system.write(
                system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600
            )
        system.run(["systemctl", "start", SERVICE])
        if record is not None:
            record.update({"phase": "started", "updated_at": system.now()})
            system.write(
                system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600
            )
        system.health(system.p.etc / "network.env")
        if record is not None:
            record.update({"phase": "healthy", "updated_at": system.now()})
            system.write(
                system.marker(), json.dumps(record, sort_keys=True).encode() + b"\n", 0o600
            )
    except BaseException as exc:
        try:
            system.stop_and_drain(database_path(system))
        except BaseException as stop_error:
            sys.stderr.write(f"No se pudo detener el proceso tras fallar start: {stop_error}\n")
        journal = system.run(
            ["journalctl", "-u", SERVICE, "-n", "20", "--no-pager"], check=False
        ).stdout.decode(errors="replace")
        if journal:
            sys.stderr.write("Últimas 20 líneas del servicio:\n" + journal)
        raise exc


def isolation_paths(system: System, raw: bytes | None = None) -> tuple[str, str, str]:
    source = raw if raw is not None else system.read(system.p.etc / "server.env")
    env = parse_env(source)
    keys = ("WEB_CONFIG_FILE", "WEB_UPLOADS_DIR", "MARIADB_SOCKET_DIR")
    paths = tuple(env.get(key, "") for key in keys)
    for key, value in zip(keys, paths, strict=True):
        if (
            not value
            or not Path(value).is_absolute()
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
            or ".." in Path(value).parts
        ):
            raise DeployError(f"{key} debe ser una ruta absoluta simple.")
    config, uploads, sockets = paths
    if not Path(config).is_file() or not Path(uploads).is_dir() or not Path(sockets).is_dir():
        raise DeployError("No existe config.php, uploads o el directorio de sockets indicado.")
    return config, uploads, sockets


def release_unit(system: System, release: Path) -> bytes:
    content = system.read(release / "unit.service")
    paths = isolation_paths(system)
    tokens = (b"@WEB_CONFIG_FILE@", b"@WEB_UPLOADS_DIR@", b"@MARIADB_SOCKET_DIR@")
    for token, value in zip(tokens, (path.encode() for path in paths), strict=True):
        content = content.replace(token, value)
    if any(token in content for token in tokens):
        raise DeployError("Faltan rutas en la plantilla de aislamiento systemd.")
    return content + f"\n# Miautrix release: {release.name}\n".encode("ascii")


def record_unit_digest(system: System, release: Path, rendered_unit: bytes) -> None:
    digest = hashlib.sha256(rendered_unit).hexdigest().encode() + b"\n"
    system.write(release / "unit.sha256", digest, 0o644)


def preflight(system: System, paths: tuple[str, str, str] | None = None) -> None:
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
    args = [
        "systemd-run",
        "--wait",
        "--collect",
        "--property=PrivateTmp=yes",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=ReadWritePaths=-/var/lib/miautrix-itflow-mcp",
        "--property=ProtectKernelTunables=yes",
        "--property=ProtectKernelModules=yes",
        "--property=ProtectControlGroups=yes",
        "--property=NoNewPrivileges=yes",
        "--property=RestrictSUIDSGID=yes",
        "--property=LockPersonality=yes",
        "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
        "--property=CapabilityBoundingSet=",
        "--property=AmbientCapabilities=",
    ]
    if paths is not None:
        args.append(f"--property=InaccessiblePaths={' '.join(paths)}")
    args.append("/bin/true")
    result = system.run(args, check=False)
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        if result.returncode == 226 or "NAMESPACE" in detail.upper():
            raise DeployError(
                "systemd rechazó el espacio de nombres; en Proxmox habilite nesting "
                "para este LXC y vuelva a ejecutar preflight."
            )
        raise DeployError(f"systemd-run /bin/true falló ({result.returncode}): {detail}")


def require_root(system: System) -> None:
    if not system.root():
        raise DeployError("Ejecute este comando con sudo.")


def reset_failed_if_needed(system: System) -> None:
    state = (
        system.run(["systemctl", "show", "--property=ActiveState", "--value", SERVICE], check=False)
        .stdout.decode()
        .strip()
    )
    started = (
        system.run(
            [
                "systemctl",
                "show",
                "--property=ExecMainStartTimestampMonotonic",
                "--value",
                SERVICE,
            ],
            check=False,
        )
        .stdout.decode()
        .strip()
    )
    if state in {"active", "failed"} or (state == "inactive" and started not in {"", "0"}):
        system.run(["systemctl", "reset-failed", SERVICE])


def install(
    system: System,
    bundle: Path,
    *,
    report_prepared: bool = True,
    service_was_active: bool | None = None,
) -> None:
    require_root(system)
    digest = verify_bundle(bundle)
    release = release_name(bundle, digest)
    server_env_path = system.p.etc / "server.env"
    server_env = system.read(server_env_path) or system.read(bundle / "server.env.example")
    server_env, secret_key_added = ensure_secret_key(server_env)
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
    system.owner(system.p.etc, "root", USER)
    system.owner(system.p.state)
    if secret_key_added or not server_env_path.exists():
        system.write(server_env_path, server_env, 0o600)
    system.p.tls_root.mkdir(parents=True, exist_ok=True, mode=0o750)
    system.owner(system.p.tls_root, "root", USER)
    system.mode(system.p.tls_root, 0o750)
    if dest.exists():
        if (dest / "DIGEST").read_text().strip() != digest:
            raise DeployError("El nombre de versión ya existe con otro contenido.")
    else:
        temp = Path(tempfile.mkdtemp(prefix=".building-", dir=dest.parent))
        try:
            system.copy_bundle(bundle, temp / "bundle")
            payload = temp / "bundle"
            for name in (
                "check-isolation.py",
                "database_helper.py",
                "mcp_deploy.py",
                "unit.service",
            ):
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
            system.stabilize_venv_scripts(temp / "venv")
            for name in (
                "check-isolation.py",
                "database_helper.py",
                "mcp_deploy.py",
                "unit.service",
                "TARGET",
            ):
                shutil.copy2(payload / name, temp / name)
            system.mode(temp / "check-isolation.py", 0o755)
            for name in ("database_helper.py", "mcp_deploy.py", "unit.service", "TARGET"):
                system.mode(temp / name, 0o644)
            (temp / "DIGEST").write_text(digest + "\n")
            system.remove(payload)
            system.mode(temp, 0o755)
            temp.rename(dest)
        except BaseException:
            system.remove(temp)
            raise
    if not (system.p.etc / "network.env").exists():
        system.write(system.p.etc / "network.env", b"MCP_BIND=127.0.0.1\nMCP_PORT=8765\n", 0o600)
    current = system.p.base / "current"
    if not current.exists():
        system.replace_link(system.p.base / "current", dest)
        system.write(system.p.isolation, system.read(dest / "check-isolation.py"), 0o755)
        rendered_unit = release_unit(system, dest)
        system.write(system.p.unit, rendered_unit)
        record_unit_digest(system, dest, rendered_unit)
        system.run(["systemd-analyze", "verify", str(system.p.unit)])
        system.run(["systemctl", "daemon-reload"])
    else:
        selected = current.resolve()
        if selected == dest and not system.p.unit.exists():
            system.write(system.p.isolation, system.read(dest / "check-isolation.py"), 0o755)
            rendered_unit = release_unit(system, dest)
            system.write(system.p.unit, rendered_unit)
            record_unit_digest(system, dest, rendered_unit)
            system.run(["systemd-analyze", "verify", str(system.p.unit)])
            system.run(["systemctl", "daemon-reload"])
    active = system.active() if service_was_active is None else service_was_active
    if current.is_symlink() and current.resolve() == dest and not active:
        migrate_database(system, dest)
    if report_prepared:
        sys.stdout.write(
            f"Instalación preparada en {dest}. Revise la configuración y ejecute start.\n"
        )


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
        validate_bind_address(system, address)
        values = {
            "MCP_BIND": str(address),
            "MCP_PORT": "8765",
            "MCP_ALLOWED_SOURCES": sources,
            # Exposed binds must allow the owner's public hostname. Keep the
            # address first so health checks match an IP-SAN LAN certificate.
            "MCP_ALLOWED_HOSTS": f"{address},{PUBLIC_HOST}",
            "MCP_TLS_CERT_FILE": args.cert,
            "MCP_TLS_KEY_FILE": args.key,
        }
        if not all((args.cert, args.key)):
            raise DeployError("TLS exige certificado servidor y clave.")
        validate_tls_material(system, str(address), args.cert, args.key)
    content = ("".join(f"{k}={v}\n" for k, v in values.items())).encode()
    system.mark(
        "set-network",
        previous="network",
        was_active=was_active,
        backup={"network": old.hex()},
    )
    try:
        system.write(path, content, 0o600)
        service_check(system)
        if was_active:
            system.mark(
                "set-network",
                previous="network",
                was_active=True,
                phase="service-starting",
                backup={"network": old.hex()},
            )
            reset_failed_if_needed(system)
            system.run(["systemctl", "restart", SERVICE])
            system.health(path)
        system.clear_marker()
    except BaseException as original_error:
        system.write(path, old, 0o600)
        if was_active:
            recovery_errors: list[str] = []
            try:
                reset_failed_if_needed(system)
            except DeployError as reset_error:
                recovery_errors.append(str(reset_error))
            restart = system.run(["systemctl", "restart", SERVICE], check=False)
            if restart.returncode:
                recovery_errors.append(
                    restart.stderr.decode(errors="replace").strip() or "restart falló"
                )
            if not restart.returncode:
                try:
                    system.health(path)
                except DeployError as recovery_error:
                    recovery_errors.append(str(recovery_error))
            if recovery_errors:
                raise DeployError(
                    f"Falló el cambio de red: {original_error}. También falló la recuperación; "
                    f"network.env contiene los valores previos, pero el servicio puede estar "
                    f"detenido o sin salud. Ejecute `sudo python3 -I "
                    f"{system.p.deploy / 'mcp_deploy.py'} start` y revise `status`. "
                    f"Errores: {'; '.join(recovery_errors)}"
                ) from original_error
        system.clear_marker()
        raise


def prepare_tls_generation(system: System, cert_data: bytes, key_data: bytes) -> Path:
    if not cert_data or not key_data:
        raise DeployError("El par TLS indicado está vacío.")
    system.p.tls_root.mkdir(parents=True, exist_ok=True, mode=0o750)
    system.mode(system.p.tls_root, 0o750)
    system.owner(system.p.tls_root, "root", USER)
    generation = system.p.tls_root / f"gen-{time.time_ns():x}"
    generation.mkdir(mode=0o770)
    # Keep the generation non-writable to the service account throughout creation.
    system.mode(generation, 0o700)
    system.owner(generation, "root", USER)
    chain = generation / "fullchain.pem"
    key = generation / "server-key.pem"
    try:
        system.write(chain, cert_data, 0o640)
        system.owner(chain, "root", USER)
        system.write(key, key_data, 0o640)
        system.mode(key, 0o600)
        system.owner(key, USER, USER)
        system.mode(generation, 0o750)
        system.fsync_dir(generation)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(chain), str(key))
    except (OSError, ssl.SSLError) as exc:
        system.remove(generation)
        raise DeployError("El par TLS preparado no carga junto.") from exc
    except BaseException:
        system.remove(generation)
        raise
    return generation


def tls_previous_pair(system: System, network: bytes) -> tuple[bytes, bytes] | None:
    values = parse_env(network)
    cert_path = Path(values["MCP_TLS_CERT_FILE"]) if values.get("MCP_TLS_CERT_FILE") else None
    key_path = Path(values["MCP_TLS_KEY_FILE"]) if values.get("MCP_TLS_KEY_FILE") else None
    if cert_path is None or key_path is None:
        # Upgrade older deployments whose TLS files used the pre-generation paths.
        cert_path = system.p.etc / "mcp-fullchain.pem"
        key_path = system.p.state / "mcp-server-key.pem"
    cert_data, key_data = system.read(cert_path), system.read(key_path)
    if cert_data and key_data:
        return cert_data, key_data
    return None


def prune_tls_generations(system: System, keep: str | None) -> None:
    if not system.p.tls_root.is_dir():
        return
    for generation in system.p.tls_root.glob("gen-*"):
        if generation.name != keep:
            system.secure_remove_key(generation / "server-key.pem")
            system.remove(generation)


def cleanup_tls_after_commit(system: System, keep: str | None) -> None:
    actions = (
        lambda: system.remove(system.p.deploy / "tls-previous-network.env"),
        lambda: remove_legacy_tls_files(system),
        lambda: prune_tls_generations(system, keep),
    )
    for action in actions:
        try:
            action()
        except BaseException as cleanup_error:
            sys.stderr.write(
                f"No se completó una limpieza TLS posterior a la confirmación: {cleanup_error}\n"
            )


def configure_public_tls(system: System, args: argparse.Namespace) -> None:
    require_root(system)
    address = ipaddress.ip_address(args.bind)
    if not address.is_private:
        raise DeployError("Indique una IP privada para MCP_BIND.")
    if not args.allowed_sources:
        raise DeployError("Indique MCP_ALLOWED_SOURCES explícitamente.")
    validate_bind_address(system, address)
    if not system.user_exists():
        raise DeployError("Primero ejecute install con el bundle verificado.")
    validate_public_certificate(system, args.cert, args.key)

    network_file = system.p.etc / "network.env"
    requested = {
        "MCP_BIND": str(address),
        "MCP_PORT": "8765",
        "MCP_ALLOWED_SOURCES": args.allowed_sources,
        # The exposed-bind policy forbids wildcard host patterns. The server
        # also accepts the hostname with its default port from this entry.
        "MCP_ALLOWED_HOSTS": PUBLIC_HOST,
        "MCP_TLS_CERT_FILE": str(system.p.tls_chain),
        "MCP_TLS_KEY_FILE": str(system.p.tls_key),
    }
    cert_data = system.read(args.cert)
    key_data = system.read(args.key)
    if (
        parse_env(system.read(network_file)) == requested
        and system.read(system.p.tls_chain) == cert_data
        and system.read(system.p.tls_key) == key_data
    ):
        service_check(system)
        # Files that already match are not proof that the running service
        # picked them up: an interrupted run may have been killed before the
        # restart. Only report "nothing to do" when the live listener is healthy.
        converged = True
        if system.active():
            try:
                system.health(network_file)
                ensure_serving_certificate(system, network_file, system.p.tls_chain)
            except DeployError:
                converged = False
        elif system.recovered_was_active:
            system.run(["systemctl", "start", SERVICE])
            system.health(network_file)
            ensure_serving_certificate(system, network_file, system.p.tls_chain)
            converged = True
        if converged:
            system.recovered_was_active = None
            record = system.operation_record()
            if record is not None and record.get("operation") == "configure-public-tls":
                system.clear_marker()
                try:
                    keep = system.p.tls_current.resolve(strict=True).name
                except OSError:
                    keep = None
                cleanup_tls_after_commit(system, keep)
            sys.stdout.write("TLS público ya está configurado; no se cambió nada.\n")
            return

    path = system.p.etc / "network.env"
    old_network = system.read(path)
    previous_network = system.p.deploy / "tls-previous-network.env"
    was_active = (
        system.recovered_was_active if system.recovered_was_active is not None else system.active()
    )
    system.recovered_was_active = None
    content = "".join(f"{name}={value}\n" for name, value in requested.items()).encode()
    system.write(previous_network, old_network, 0o600)
    old_pair = tls_previous_pair(system, old_network)
    previous_generation = (
        prepare_tls_generation(system, *old_pair) if old_pair is not None else None
    )
    old_target = previous_generation.name if previous_generation is not None else None
    system.mark(
        "configure-public-tls",
        desired="public-tls",
        previous="loopback"
        if not parse_env(old_network).get("MCP_TLS_CERT_FILE")
        else "public-tls",
        was_active=was_active,
        backup={"previous_generation": old_target},
    )
    if previous_generation is not None:
        system.replace_link(system.p.tls_current, previous_generation)
    new_generation = prepare_tls_generation(system, cert_data, key_data)
    committed = False
    try:
        system.owner(system.p.etc, "root", USER)
        system.mode(system.p.etc, 0o750)
        # The cert and key become visible together through this single rename.
        system.replace_link(system.p.tls_current, new_generation)
        system.write(path, content, 0o600)
        service_check(system)
        if was_active:
            system.mark(
                "configure-public-tls",
                desired="public-tls",
                previous="public-tls" if old_pair is not None else "loopback",
                was_active=True,
                phase="service-starting",
                backup={"previous_generation": old_target},
            )
            reset_failed_if_needed(system)
            system.run(["systemctl", "restart", SERVICE])
            system.health(path)
            ensure_serving_certificate(system, path, system.p.tls_chain)
        committed = True
    except BaseException as original_error:
        if committed:
            sys.stderr.write(
                f"TLS público quedó confirmado; falló la finalización posterior: {original_error}\n"
            )
            return
        recovery_errors: list[str] = []
        try:
            if old_target:
                system.replace_link(system.p.tls_current, system.p.tls_root / old_target)
            else:
                system.remove(system.p.tls_current)
            if old_network:
                system.write(path, old_network, 0o600)
            else:
                system.remove(path)
            system.remove(new_generation)
        except BaseException as restore_error:
            recovery_errors.append(f"No se restauraron los archivos de TLS: {restore_error}")
        if was_active and not recovery_errors:
            try:
                reset_failed_if_needed(system)
                system.run(["systemctl", "restart", SERVICE])
                system.health(path)
            except BaseException as restart_error:
                recovery_errors.append(f"No se recuperó el servicio anterior: {restart_error}")
        if recovery_errors:
            raise DeployError(
                f"Falló la configuración TLS ({original_error}). La recuperación también falló; "
                f"ejecute el comando `start`: "
                f"{'; '.join(recovery_errors)}. Revise `status` y el journal del servicio."
            ) from original_error
        system.remove(previous_network)
        system.clear_marker()
        raise original_error
    # After the listener has been verified the new generation is authoritative.
    # Marker removal and pruning are best-effort and cannot enter rollback.
    for action in (
        system.clear_marker,
        lambda: cleanup_tls_after_commit(system, new_generation.name),
    ):
        try:
            action()
        except BaseException as cleanup_error:
            sys.stderr.write(
                f"No se completó una limpieza TLS posterior a la confirmación: {cleanup_error}\n"
            )


def database_helper(
    system: System,
    release: Path,
    operation: str,
    database: str,
    name: str | None = None,
    digest: str | None = None,
) -> dict[str, object]:
    argv = [
        "runuser",
        "-u",
        USER,
        "--",
        str(release / "venv/bin/python"),
        "-I",
        str(release / "database_helper.py"),
        operation,
        "--state-dir",
        str(system.p.state),
        "--database",
        database,
    ]
    if name is not None:
        argv.extend(["--name", name])
    if digest is not None:
        argv.extend(["--sha256", digest])
    output = system.run(argv).stdout
    value = json.loads(output)
    if not isinstance(value, dict):
        raise DeployError("El ayudante SQLite devolvió metadatos incorrectos.")
    return value


def validate_tls_material(system: System, address: str, cert: str | None, key: str | None) -> None:
    if not cert or not key:
        raise DeployError("TLS exige certificado servidor y clave.")
    # El certificado de origen que exige D-23 solo lleva SAN DNS, así que basta
    # con que cubra el nombre público; un certificado LAN con SAN de IP también
    # sirve. Exigir la IP dejaría inusable el par del owner (ERR-043).
    covers_host = not system.run(
        ["openssl", "x509", "-in", cert, "-noout", "-checkhost", PUBLIC_HOST], check=False
    ).returncode
    if not covers_host:
        certificate = system.run(
            ["openssl", "x509", "-in", cert, "-noout", "-checkip", address], check=False
        )
        if certificate.returncode:
            detail = certificate.stderr.decode(errors="replace").strip()
            raise DeployError(
                "El certificado TLS no cubre ni "
                f"{PUBLIC_HOST} ni la IP MCP_BIND: "
                f"{detail or 'ninguno de los dos aparece en el SAN.'}"
            )
    public_certificate_key = system.run(
        ["openssl", "x509", "-in", cert, "-pubkey", "-noout"]
    ).stdout
    public_private_key = system.run(["openssl", "pkey", "-in", key, "-pubout"]).stdout
    if public_certificate_key != public_private_key:
        raise DeployError("El certificado TLS no corresponde a la clave privada indicada.")


def certificate_expiry(system: System, cert: Path) -> tuple[datetime.datetime, int]:
    result = system.run(["openssl", "x509", "-in", str(cert), "-noout", "-enddate"])
    value = result.stdout.decode(errors="strict").strip().removeprefix("notAfter=")
    expiry = datetime.datetime.strptime(value, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.UTC)
    remaining = int((expiry - datetime.datetime.now(datetime.UTC)).total_seconds() // 86400)
    return expiry, remaining


def validate_public_certificate(system: System, cert: Path, key: Path) -> None:
    for label, path in (("certificado", cert), ("clave", key)):
        info = system.run(
            [
                "python3",
                "-I",
                "-c",
                "import os,stat,sys; "
                "print('regular' if stat.S_ISREG(os.lstat(sys.argv[1]).st_mode) else 'other')",
                str(path),
            ],
            check=False,
        )
        if info.returncode or info.stdout.strip() != b"regular":
            raise DeployError(f"El {label} indicado no es un archivo regular.")
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cert), str(key))
    except (OSError, ssl.SSLError) as exc:
        raise DeployError("No se pudo cargar el certificado y la clave TLS indicados.") from exc
    pem = cert.read_bytes()
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S)
    remainder = re.sub(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", b"", pem, flags=re.S
    )
    if not blocks or remainder.strip():
        raise DeployError("El archivo de certificado contiene bloques PEM inválidos.")
    for index, block in enumerate(blocks):
        parsed = system.run(["openssl", "x509", "-noout"], input_data=block, check=False)
        if parsed.returncode:
            raise DeployError("No se pudo leer un bloque del certificado TLS indicado.")
        constraints = system.run(
            ["openssl", "x509", "-noout", "-ext", "basicConstraints"],
            input_data=block,
            check=False,
        ).stdout.decode(errors="replace")
        is_ca = "CA:TRUE" in constraints
        if (index == 0 and is_ca) or (index > 0 and not is_ca):
            raise DeployError(
                "El archivo debe contener una sola hoja seguida únicamente por certificados CA."
            )
    check_host = system.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-checkhost", PUBLIC_HOST],
        check=False,
    )
    if check_host.returncode:
        raise DeployError("El certificado no cubre mcp-flow.miautrix.tech.")
    info = system.run(
        [
            "python3",
            "-I",
            "-c",
            "import os,stat,sys; s=os.lstat(sys.argv[1]); "
            "print('regular' if stat.S_ISREG(s.st_mode) else 'other')",
            str(key),
        ],
        check=False,
    )
    if info.returncode or info.stdout.strip() != b"regular":
        raise DeployError(
            "La clave indicada no es un archivo regular. Tras instalarla, elimine su copia "
            f"manual; la copia protegida queda en {TLS_KEY}."
        )
    cert_dates = system.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-startdate", "-enddate"]
    )
    dates = dict(
        line.split("=", maxsplit=1)
        for line in cert_dates.stdout.decode(errors="strict").splitlines()
        if "=" in line
    )
    try:
        not_before = datetime.datetime.strptime(dates["notBefore"], "%b %d %H:%M:%S %Y %Z").replace(
            tzinfo=datetime.UTC
        )
        not_after = datetime.datetime.strptime(dates["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(
            tzinfo=datetime.UTC
        )
    except (KeyError, ValueError) as exc:
        raise DeployError("No se pudieron leer las fechas del certificado.") from exc
    now = datetime.datetime.now(datetime.UTC)
    if now < not_before:
        raise DeployError(f"El certificado aún no es válido; comienza {not_before.isoformat()}.")
    if now >= not_after:
        raise DeployError(f"El certificado expiró {not_after.isoformat()}.")
    cert_public = system.run(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
    key_public = system.run(["openssl", "pkey", "-in", str(key), "-pubout"], check=False)
    if key_public.returncode:
        raise DeployError(
            "No se pudo leer la clave privada. Elimine su copia manual después de instalar; "
            f"la copia protegida queda en {TLS_KEY}."
        )
    if cert_public.stdout != key_public.stdout:
        raise DeployError("El certificado no corresponde a la clave privada indicada.")


def remove_legacy_tls_files(system: System) -> None:
    legacy_key = system.p.state / "mcp-server-key.pem"
    previous_key = system.p.deploy / "tls-previous-key.pem"
    for key in (legacy_key, previous_key):
        system.secure_remove_key(key)
    tls_root = system.p.state / "tls"
    if tls_root.is_dir():
        for key in tls_root.rglob("server-key.pem"):
            system.secure_remove_key(key)
        for key in tls_root.rglob("*key*.pem"):
            if key.is_file():
                system.secure_remove_key(key)
    for path in (
        system.p.etc / "mcp-fullchain.pem",
        tls_root,
        system.p.deploy / "tls-previous-fullchain.pem",
    ):
        system.remove(path)


def ensure_serving_certificate(system: System, env_file: Path, cert: Path) -> None:
    env = parse_env(system.read(env_file))
    bind = env.get("MCP_BIND", "127.0.0.1")
    port = env.get("MCP_PORT", "8765")
    host = PUBLIC_HOST if env.get("MCP_TLS_CERT_FILE") else bind
    address = f"[{bind}]" if ":" in bind else bind
    result = system.run(
        ["openssl", "s_client", "-connect", f"{address}:{port}", "-servername", host, "-showcerts"],
        check=False,
        timeout=5,
    )
    match = re.search(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
        result.stdout,
        re.S,
    )
    if result.returncode and not match:
        raise DeployError("No se pudo leer el certificado TLS que sirve el MCP.")
    if not match:
        raise DeployError("El MCP no presentó un certificado TLS.")
    disk = system.run(
        ["openssl", "x509", "-in", str(cert), "-noout", "-fingerprint", "-sha256"], check=False
    )
    live = system.run(
        ["openssl", "x509", "-noout", "-fingerprint", "-sha256"],
        input_data=match.group(0),
        check=False,
    )
    if disk.returncode or live.returncode or disk.stdout != live.stdout:
        raise DeployError("El certificado que sirve el MCP no coincide con el instalado.")


def remove_private_key(system: System) -> None:
    # Generation directories are root-owned and read-only to the service user;
    # root must remove the key before removing the generation tree.
    try:
        current_generation = system.p.tls_current.resolve(strict=True)
    except FileNotFoundError:
        return
    system.secure_remove_key(current_generation / "server-key.pem")


def validate_bind_address(
    system: System, address: ipaddress.IPv4Address | ipaddress.IPv6Address
) -> None:
    interfaces = json.loads(system.run(["ip", "-j", "address", "show"]).stdout)
    found = any(
        ipaddress.ip_address(info["local"]) == address
        for interface in interfaces
        for info in interface.get("addr_info", [])
    )
    if not found:
        raise DeployError("MCP_BIND no pertenece a una interfaz local.")
    if system.active():
        return
    listeners = system.run(["ss", "-H", "-ltn"]).stdout.decode().splitlines()
    for line in listeners:
        fields = line.split()
        if len(fields) < 4:
            continue
        host, separator, port = fields[3].rpartition(":")
        host = host.removeprefix("[").removesuffix("]")
        try:
            listener_address = ipaddress.ip_address(host)
        except ValueError:
            listener_address = None
        conflicts = host == "*" or listener_address == address
        conflicts = conflicts or (listener_address is not None and listener_address.is_unspecified)
        if separator and port == "8765" and conflicts:
            raise DeployError("El puerto 8765 de MCP_BIND ya está ocupado.")


def database_path(system: System) -> str:
    env = parse_env(system.read(system.p.etc / "server.env"))
    return env.get("MCP_DB_PATH", str(system.p.state / "operations.sqlite3"))


def service_check(system: System) -> None:
    values = parse_env(system.read(system.p.etc / "server.env"))
    network = parse_env(system.read(system.p.etc / "network.env"))
    values.update(network)
    current = system.p.base / "current"
    if current.exists():
        try:
            configured = Path(values.get("MCP_DB_PATH", str(system.p.state / "operations.sqlite3")))
            schema = read_database_schema(configured)
            expected = bundle_schema(current.resolve(strict=True))
        except (OSError, ValueError, sqlite3.Error, DeployError):
            raise DeployError(
                "La base SQLite configurada no existe o no tiene un esquema preparado; "
                "ejecute install o upgrade con el MCP_DB_PATH correcto."
            ) from None
        if not isinstance(schema, int) or schema < expected:
            raise DeployError(
                "La base SQLite configurada no existe o no tiene el esquema requerido; "
                "ejecute install o upgrade con el MCP_DB_PATH correcto."
            )
    if network.get("MCP_TLS_CERT_FILE"):
        if not network.get("MCP_TLS_KEY_FILE"):
            raise DeployError("Falta la clave TLS configurada.")
        cert = Path(network["MCP_TLS_CERT_FILE"])
        key = Path(network["MCP_TLS_KEY_FILE"])
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(cert), str(key))
        except (OSError, ssl.SSLError) as exc:
            raise DeployError("El certificado y la clave TLS instalados no cargan juntos.") from exc
        expiry, days = certificate_expiry(system, cert)
        sys.stdout.write(
            f"Certificado TLS: not-after={expiry.isoformat()} días-restantes={days}.\n"
        )
        if days < 0:
            raise DeployError(f"El certificado TLS expiró {expiry.isoformat()}.")
        if days < 30:
            sys.stdout.write(
                f"Aviso: el certificado TLS vence {expiry.isoformat()} ({days} días).\n"
            )
    values["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    system.run(
        [
            "runuser",
            "--preserve-environment",
            "-u",
            USER,
            "--",
            str(system.p.base / "current/venv/bin/miautrix-itflow-mcp"),
            "check",
        ],
        env=values,
    )
    sys.stdout.write("Configuración válida; no se contactó ITFlow.\n")


def recovery_failure(system: System, operation: str, errors: list[str]) -> DeployError:
    release = (
        system.run(["readlink", str(system.p.base / "current")], check=False)
        .stdout.decode()
        .strip()
        or "missing"
    )
    service = "active" if system.active() else "stopped"
    pid = (
        system.run(["systemctl", "show", "--property=MainPID", "--value", SERVICE], check=False)
        .stdout.decode()
        .strip()
    )
    process = "none"
    if pid.isdigit() and int(pid):
        process = system.run(["readlink", f"/proc/{pid}/exe"], check=False).stdout.decode().strip()
    db_state = (
        "desconocido; el backup requiere restauración manual"
        if any("SQLite" in error for error in errors)
        else "restaurada al backup anterior"
    )
    command = f"sudo python3 -I {sys.argv[0]} status"
    details = "; ".join(errors)
    return DeployError(
        f"{operation}: recuperación incompleta ({details}). current apunta a {release}; "
        f"el servicio está {service} y el proceso es {process}; "
        f"la base {database_path(system)} está {db_state}. "
        f"No inicie el MCP. Siguiente comando: {command}. Después restaure el snapshot del LXC."
    )


def backup(system: System, release: Path | None = None) -> dict[str, object]:
    selected = release or (system.p.base / "current").resolve()
    name = f"database-{system.now()}.sqlite3"
    result = database_helper(system, selected, "backup", database_path(system), name)
    listing = database_helper(system, selected, "list", database_path(system))
    copies = listing.get("backups")
    if not isinstance(copies, list) or any(not isinstance(item, str) for item in copies):
        raise DeployError("El ayudante SQLite devolvió una lista de copias inválida.")
    rollback = system.read(system.p.deploy / "rollback.json")
    protected: str | None = None
    if rollback:
        try:
            value = json.loads(rollback)
            name = value.get("backup")
            protected = name if isinstance(name, str) else None
        except (json.JSONDecodeError, AttributeError) as exc:
            raise DeployError(
                "El registro de rollback está dañado; no se podarán backups."
            ) from exc
    retained = [name for name in copies if name != protected]
    keep = set(retained[:14]) | ({protected} if protected else set())
    for extra in copies:
        if extra not in keep:
            database_helper(system, selected, "delete", database_path(system), extra)
    return result


def restore_database(system: System, release: Path, name: str, digest: str) -> None:
    database_helper(system, release, "restore", database_path(system), name, digest)


def upgrade(system: System, bundle: Path, was_active: bool | None = None) -> None:
    require_root(system)
    if was_active is None:
        was_active = system.active()
    current = (system.p.base / "current").resolve()
    if not current.is_dir():
        raise DeployError("No hay una instalación actual para actualizar.")
    install(system, bundle, report_prepared=False, service_was_active=was_active)
    new = system.p.base / "releases" / release_name(bundle, verify_bundle(bundle))
    if new == current:
        unit = (
            system.run(
                ["systemctl", "show", "--property=FragmentPath", "--value", SERVICE], check=False
            )
            .stdout.decode()
            .strip()
        )
        loaded = (
            system.run(
                ["systemctl", "show", "--property=NeedDaemonReload", "--value", SERVICE],
                check=False,
            )
            .stdout.decode()
            .strip()
        )
        schema = database_helper(system, current, "schema", database_path(system)).get("schema")
        expected_unit = release_unit(system, current)
        if (
            not (system.p.base / "current").is_symlink()
            or (system.p.base / "current").resolve() != current
            or not system.p.unit.is_file()
            or system.p.unit.read_bytes() != expected_unit
            or unit != str(system.p.unit)
            or loaded not in {"no", ""}
            or schema != bundle_schema(bundle)
        ):
            raise DeployError(
                "La versión coincide, pero link, unit, schema o estado del servicio no convergen."
            )
        service_active = system.active()
        if service_active != was_active:
            raise DeployError(
                "La versión coincide, pero el estado real del servicio no coincide "
                "con la intención del upgrade."
            )
        if service_active:
            system.health(system.p.etc / "network.env")
        service_active = system.active()
        if service_active != was_active:
            raise DeployError(
                "Tras comprobar la salud, el estado real del servicio no coincide "
                "con la intención del upgrade."
            )
        sys.stdout.write(
            f"Upgrade completado: {current.name}; "
            f"servicio={'activo' if service_active else 'detenido'}.\n"
        )
        return
    if was_active:
        system.stop_and_drain(database_path(system))
    try:
        database = backup(system, current)
    except BaseException:
        if was_active:
            activate(system, current)
        raise
    metadata = {
        "previous": current.name,
        "backup": database.get("name"),
        "schema": database.get("schema"),
        "sha256": database.get("sha256"),
        "was_active": was_active,
        "phase": "prepared",
    }
    try:
        if bundle_schema(new) >= 5:
            migrate_database(system, new)
            migrate_legacy_configuration(system, new)
        system.mark(
            "upgrade",
            desired=new.name,
            previous=current.name,
            was_active=was_active,
            phase="database-backed-up",
            backup=database,
        )
        activate(system, new)
        if not was_active:
            system.stop_and_drain(database_path(system))
        metadata["phase"] = "activated"
        system.write(
            system.p.deploy / "rollback.json",
            json.dumps(metadata, sort_keys=True).encode() + b"\n",
            0o600,
        )
    except BaseException as exc:
        errors: list[str] = []
        try:
            system.stop_and_drain(database_path(system))
        except BaseException as restore_error:
            errors.append(f"SQLite no se restauró porque el servicio no se detuvo: {restore_error}")
        if not errors:
            try:
                backup_name, backup_hash = metadata["backup"], metadata["sha256"]
                if isinstance(backup_name, str) and isinstance(backup_hash, str):
                    restore_database(system, current, backup_name, backup_hash)
            except BaseException as restore_error:
                errors.append(f"SQLite: {restore_error}")
        try:
            activate(system, current)
            if not was_active:
                system.stop_and_drain(database_path(system))
        except BaseException as activate_error:
            errors.append(f"release: {activate_error}")
        if errors:
            raise recovery_failure(system, f"Falló la actualización ({exc})", errors) from exc
        system.clear_marker()
        raise
    service_active = system.active()
    if service_active != was_active:
        raise DeployError(
            "Tras comprobar la salud, el estado real del servicio no coincide "
            "con la intención del upgrade."
        )
    sys.stdout.write(
        f"Upgrade completado: {new.name}; servicio={'activo' if service_active else 'detenido'}.\n"
    )


def rollback_plan(
    system: System, yes: bool, preview: bool = False
) -> tuple[Path, dict[str, object], bool]:
    current = (system.p.base / "current").resolve()
    saved = system.read(system.p.deploy / "rollback.json")
    if not saved:
        raise DeployError("No hay actualización previa registrada.")
    metadata = json.loads(saved)
    target_name = metadata.get("previous")
    if not isinstance(target_name, str) or not re.fullmatch(r"release-[0-9a-f]{16}", target_name):
        raise DeployError("Metadatos de rollback inválidos.")
    previous = system.p.base / "releases" / target_name
    if not previous.is_dir() or previous.parent != system.p.base / "releases":
        raise DeployError("La versión anterior no existe dentro de releases.")
    if bundle_schema(current) >= 5 and bundle_schema(previous) < 5:
        raise DeployError("No se permite rollback a una versión anterior a 1.5.0.")
    current_schema = database_helper(system, current, "schema", database_path(system)).get("schema")
    restore = current_schema != metadata.get("schema")
    if restore:
        sys.stdout.write("Se perderán las operaciones desde el backup y sus claves de duplicado.\n")
        if not yes and not preview:
            raise DeployError("Confirme con --yes tras revisar las operaciones que se perderán.")
        name, digest = metadata.get("backup"), metadata.get("sha256")
        if not isinstance(name, str) or not isinstance(digest, str):
            raise DeployError("No existe un backup válido para este rollback.")
    return previous, metadata, restore


def rollback(system: System, yes: bool, preview: bool = False) -> None:
    require_root(system)
    previous, metadata, restore = rollback_plan(system, yes, preview)
    if preview:
        sys.stdout.write(
            f"Rollback preparado: {previous.name}; restaurar base={'sí' if restore else 'no'}. "
            "No se cambió nada.\n"
        )
        return
    current = (system.p.base / "current").resolve()
    was_active = system.active()
    current_backup: dict[str, object] | None = None
    system.mark(
        "rollback",
        desired=previous.name,
        previous=current.name,
        was_active=was_active,
    )
    try:
        system.stop_and_drain(database_path(system))
        if restore:
            name, digest = metadata.get("backup"), metadata.get("sha256")
            if not isinstance(name, str) or not isinstance(digest, str):
                raise DeployError("No existe un backup válido para este rollback.")
            current_backup = backup(system, current)
            system.mark(
                "rollback",
                desired=previous.name,
                previous=current.name,
                was_active=was_active,
                phase="database-backed-up",
                backup=current_backup,
            )
            restore_database(system, current, name, digest)
        activate(system, previous)
        if not was_active:
            system.stop_and_drain(database_path(system))
    except BaseException as exc:
        errors: list[str] = []
        try:
            system.stop_and_drain(database_path(system))
        except BaseException as stop_error:
            errors.append(f"SQLite no se restauró porque el servicio no se detuvo: {stop_error}")
        if current_backup is not None and not errors:
            try:
                name, digest = current_backup.get("name"), current_backup.get("sha256")
                if isinstance(name, str) and isinstance(digest, str):
                    restore_database(system, current, name, digest)
            except BaseException as db_error:
                errors.append(f"SQLite: {db_error}")
        try:
            activate(system, current)
            if not was_active:
                system.stop_and_drain(database_path(system))
        except BaseException as activation_error:
            errors.append(f"release: {activation_error}")
        if errors:
            raise recovery_failure(system, f"Falló rollback ({exc})", errors) from exc
        system.clear_marker()
        raise


def status(system: System) -> None:
    current = system.p.base / "current"
    active = system.active()
    pid = (
        system.run(["systemctl", "show", "--property=MainPID", "--value", SERVICE], check=False)
        .stdout.decode()
        .strip()
    )
    running = "desconocido"
    if pid.isdigit() and int(pid):
        running = system.run(["readlink", f"/proc/{pid}/exe"], check=False).stdout.decode().strip()
    unit = (
        system.run(
            ["systemctl", "show", "--property=FragmentPath", "--value", SERVICE], check=False
        )
        .stdout.decode()
        .strip()
        or "not loaded"
    )
    health = "not checked"
    if active:
        try:
            system.health(system.p.etc / "network.env")
            health = "healthy"
        except DeployError as exc:
            health = f"unhealthy: {exc}"
    isolation = "not verified (service stopped)"
    if active and pid.isdigit() and int(pid):
        isolation = "verified in service namespace"
        try:
            expected = set(isolation_paths(system))
            mountinfo = system.run(["cat", f"/proc/{pid}/mountinfo"]).stdout.decode()
            hidden_mounts = set()
            for line in mountinfo.splitlines():
                fields = line.split()
                if len(fields) > 5 and fields[3].startswith("/systemd/inaccessible/"):
                    hidden_mounts.add(fields[4])
            if not expected.issubset(hidden_mounts):
                isolation = "FAILED: configured paths are not all inaccessible mounts"
        except DeployError:
            isolation = "FAILED: configured path is missing"
    last_backup = "none"
    if current.is_dir():
        try:
            listing = database_helper(system, current.resolve(), "list", database_path(system))
            backups = listing.get("backups")
            if isinstance(backups, list) and backups:
                last_backup = str(backups[0])
        except (DeployError, ValueError):
            last_backup = "unavailable"
    sys.stdout.write(f"service={'active' if active else 'stopped'}\n")
    sys.stdout.write(
        f"tls-root={system.p.tls_root}\ntls-chain={system.p.tls_chain}\ntls-key={system.p.tls_key}\n"
    )
    sys.stdout.write(f"unit={unit}\nhealth={health}\nisolation={isolation}\n")
    sys.stdout.write(f"last backup={last_backup}\n")
    network = parse_env(system.read(system.p.etc / "network.env"))
    expired = False
    if network.get("MCP_TLS_CERT_FILE"):
        try:
            expiry, days = certificate_expiry(system, Path(network["MCP_TLS_CERT_FILE"]))
            sys.stdout.write(f"certificate not-after={expiry.isoformat()} days-remaining={days}\n")
            if days < 0:
                expired = True
                sys.stdout.write("certificate=expired\n")
            elif days < 30:
                sys.stdout.write("certificate warning=less than 30 days remain\n")
        except DeployError as exc:
            sys.stdout.write(f"certificate=unavailable ({exc})\n")
    sys.stdout.write(
        f"release={current.resolve() if current.exists() else 'none'}\nprocess={running}\n"
    )
    marker = system.read(system.marker()) or system.read(system.p.etc / "operation-interrupted")
    sys.stdout.write(f"interrupted={marker.decode().strip() if marker else 'no'}\n")
    rollback = system.read(system.p.deploy / "rollback.json")
    if rollback:
        rollback_blocked = False
        try:
            metadata = json.loads(rollback)
            name = metadata.get("backup")
            previous_name = metadata.get("previous")
            previous = (
                system.p.base / "releases" / previous_name
                if isinstance(previous_name, str)
                else None
            )
            rollback_blocked = bool(
                current.is_dir()
                and previous is not None
                and isinstance(previous_name, str)
                and re.fullmatch(r"release-[0-9a-f]{16}", previous_name)
                and previous.is_dir()
                and bundle_schema(current.resolve()) >= 5
                and bundle_schema(previous) < 5
            )
            available = False
            if isinstance(name, str) and current.is_dir():
                listed = database_helper(
                    system, current.resolve(), "list", database_path(system)
                ).get("backups")
                available = isinstance(listed, list) and name in listed
            if rollback_blocked:
                sys.stdout.write("rollback=unavailable-before-1.5\n")
                backup_status = "available-forensic-only" if available else "missing"
            else:
                backup_status = "available" if available else "missing"
            sys.stdout.write(f"rollback-target-backup={backup_status}\n")
        except (DeployError, ValueError, json.JSONDecodeError, AttributeError):
            if rollback_blocked:
                sys.stdout.write("rollback=unavailable-before-1.5\n")
            sys.stdout.write("rollback-target-backup=unavailable\n")
    if expired:
        raise DeployError("El certificado TLS instalado está expirado.")


def recover_interrupted(system: System, command: str) -> None:
    record = system.operation_record()
    if record is None:
        return
    if record.get("operation") != command:
        raise DeployError(
            "Hay una operación interrumpida. Repita el mismo comando para recuperarla, "
            "o revise status antes de decidir."
        )
    operation = record.get("operation")
    previous_name = record.get("previous")
    was_active = record.get("was_active") is True
    backup_value = record.get("backup")
    if operation == "install" and not isinstance(previous_name, str):
        if system.active():
            system.run(["systemctl", "stop", SERVICE])
        system.remove(system.p.base / "current")
        had_unit = system.p.unit.exists()
        system.remove(system.p.unit)
        system.remove(system.p.isolation)
        if had_unit:
            system.run(["systemctl", "daemon-reload"])
        releases = system.p.base / "releases"
        if releases.is_dir():
            for stale in releases.glob(".building-*"):
                system.remove(stale)
        system.clear_marker()
        return
    if operation == "configure-public-tls":
        network = system.p.etc / "network.env"
        previous_network = system.p.deploy / "tls-previous-network.env"
        backup = record.get("backup")
        generation_name = backup.get("previous_generation") if isinstance(backup, dict) else None
        if isinstance(generation_name, str) and re.fullmatch(r"gen-[0-9a-f]+", generation_name):
            generation = system.p.tls_root / generation_name
            if not generation.is_dir():
                raise DeployError(
                    "No existe la generación TLS previa para recuperar; revise el servicio con "
                    "el comando `start`."
                )
            system.replace_link(system.p.tls_current, generation)
        elif record.get("previous") == "loopback":
            system.remove(system.p.tls_current)
        else:
            raise DeployError(
                "No existe el par TLS previo para recuperar la operación; revise el servicio "
                "con el comando `start`."
            )
        if previous_network.is_file():
            system.write(network, system.read(previous_network), 0o600)
        system.recovered_was_active = was_active if command == "configure-public-tls" else None
        if was_active and command != "configure-public-tls":
            system.mark(
                "configure-public-tls",
                previous=str(record.get("previous") or "loopback"),
                was_active=True,
                phase="service-starting",
                backup=backup if isinstance(backup, dict) else None,
            )
            reset_failed_if_needed(system)
            try:
                system.run(["systemctl", "start", SERVICE])
                system.health(network)
                restored_values = parse_env(system.read(network))
                if restored_values.get("MCP_TLS_CERT_FILE"):
                    ensure_serving_certificate(
                        system, network, Path(restored_values["MCP_TLS_CERT_FILE"])
                    )
            except (DeployError, OSError) as exc:
                raise DeployError(
                    "No se pudo recuperar y verificar el servicio; ejecute el comando `start`: "
                    f"{exc}"
                ) from exc
        # Keep the durable intent until a later configure retry has verified
        # the requested listener. This survives another interruption.
        return
    if operation == "set-network":
        saved_network = backup_value.get("network") if isinstance(backup_value, dict) else None
        if not isinstance(saved_network, str):
            raise DeployError("El registro no contiene la configuración de red previa.")
        network = system.p.etc / "network.env"
        system.write(network, bytes.fromhex(saved_network), 0o600)
        if was_active:
            system.mark(
                "set-network",
                previous="network",
                was_active=True,
                phase="service-starting",
                backup=backup_value if isinstance(backup_value, dict) else None,
            )
            reset_failed_if_needed(system)
            system.run(["systemctl", "restart", SERVICE])
            system.health(network)
        system.clear_marker()
        return
    if operation == "uninstall":
        return
    if not isinstance(previous_name, str) or not re.fullmatch(
        r"release-[0-9a-f]{16}", previous_name
    ):
        raise DeployError("El registro no identifica una versión previa segura.")
    previous = system.p.base / "releases" / previous_name
    if not previous.is_dir() or previous.parent != system.p.base / "releases":
        raise DeployError("La versión previa del registro no existe; conserve la snapshot.")
    system.stop_and_drain(database_path(system))
    if isinstance(backup_value, dict):
        backup_name = backup_value.get("name")
        backup_hash = backup_value.get("sha256")
        if isinstance(backup_name, str) and isinstance(backup_hash, str):
            restore_database(system, previous, backup_name, backup_hash)
    activate(system, previous, start=was_active)
    if not was_active:
        system.stop_and_drain(database_path(system))
    system.clear_marker()


def start_service(system: System) -> None:
    was_active = system.active()
    try:
        service_check(system)
        if was_active:
            system.health(system.p.etc / "network.env")
            system.run(["systemctl", "enable", SERVICE])
            record = system.operation_record()
            if record is not None:
                operation = str(record.get("operation", "desconocida"))
                sys.stdout.write(
                    f"El servicio ya está sano; queda pendiente la operación {operation}. "
                    f"Repita el comando {operation} para recuperarla.\n"
                )
            return
        reset_failed_if_needed(system)
        release = (system.p.base / "current").resolve()
        if bundle_schema(release) >= 5:
            migrate_legacy_configuration(system, release)
        system.run(["systemctl", "start", SERVICE])
        system.health(system.p.etc / "network.env")
        system.run(["systemctl", "enable", SERVICE])
    except BaseException as exc:
        if not was_active:
            stopped = False
            try:
                system.stop_and_drain(database_path(system))
                stopped = True
            except BaseException as stop_error:
                sys.stderr.write(f"No se pudo detener el proceso tras fallar start: {stop_error}\n")
            if stopped:
                system.clear_marker()
        journal = system.run(
            ["journalctl", "-u", SERVICE, "-n", "20", "--no-pager"], check=False
        ).stdout.decode(errors="replace")
        if journal:
            sys.stderr.write("Últimas 20 líneas del servicio:\n" + journal)
        raise exc


def uninstall(system: System, yes: bool) -> None:
    if not yes:
        raise DeployError("Repita con --yes tras revisar el runbook.")
    if system.p.unit.exists():
        system.run(["systemctl", "disable", "--now", SERVICE])
    remove_private_key(system)
    remove_legacy_tls_files(system)
    system.write(
        system.p.etc / "network.env",
        b"MCP_BIND=127.0.0.1\nMCP_PORT=8765\n",
        0o600,
    )
    system.remove(system.p.tls_chain)
    # Remove every generation and legacy recovery copy before deleting the
    # service identity. A failed unlink is a failed uninstall.
    prune_tls_generations(system, keep=None)
    system.remove(system.p.tls_root)
    for path in (
        system.p.deploy / "tls-previous-fullchain.pem",
        system.p.deploy / "tls-previous-key.pem",
        system.p.deploy / "tls-previous-network.env",
        system.p.etc / "mcp-fullchain.pem",
        system.p.state / "mcp-server-key.pem",
    ):
        if path.name in {"tls-previous-key.pem", "mcp-server-key.pem"}:
            system.secure_remove_key(path)
        else:
            system.remove(path)
    if system.p.tls_root.exists() or any(
        path.exists()
        for path in (
            system.p.deploy / "tls-previous-fullchain.pem",
            system.p.deploy / "tls-previous-key.pem",
            system.p.deploy / "tls-previous-network.env",
            system.p.etc / "mcp-fullchain.pem",
            system.p.state / "mcp-server-key.pem",
        )
    ):
        raise DeployError("No se pudieron eliminar todas las copias TLS protegidas.")
    system.remove(system.p.unit)
    system.run(["systemctl", "daemon-reload"])
    system.remove(system.p.base)
    system.run(["userdel", USER], check=False)
    sys.stdout.write(f"Conserve {system.p.etc}, {system.p.state} y {system.p.deploy}.\n")


def boot_guard(system: System) -> None:
    current = system.p.base / "current"
    try:
        release = current.resolve(strict=True)
    except OSError as exc:
        raise BootGuardDenied("La versión enlazada no es válida.") from exc
    if release.parent != system.p.base / "releases" or not release.is_dir():
        raise BootGuardDenied("La versión enlazada no es válida.")
    try:
        unit_digest = (release / "unit.sha256").read_text(encoding="ascii").strip()
        unit_matches = hashlib.sha256(system.p.unit.read_bytes()).hexdigest() == unit_digest
    except OSError as exc:
        raise BootGuardDenied("La unidad no coincide con la versión enlazada.") from exc
    if not re.fullmatch(r"[0-9a-f]{64}", unit_digest) or not unit_matches:
        raise BootGuardDenied("La unidad no coincide con la versión enlazada.")
    try:
        expected_schema = bundle_schema(release)
        configured_database = os.environ.get("MCP_DB_PATH")
        if not configured_database:
            raise DeployError("MCP_DB_PATH no está configurado para el servicio.")
        database_schema = read_database_schema(Path(configured_database))
    except (DeployError, OSError, ValueError, sqlite3.Error) as exc:
        raise BootGuardDenied("No se pudo comprobar el esquema de la base de datos.") from exc
    if not isinstance(database_schema, int) or database_schema < expected_schema:
        raise BootGuardDenied(
            "La base de datos está por detrás del esquema de la versión enlazada."
        )


def read_database_schema(database: Path) -> int | None:
    with contextlib.closing(
        sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    ) as connection:
        row = connection.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else None


def guarded_run(system: System) -> None:
    boot_guard(system)
    executable = system.p.base / "current/venv/bin/miautrix-itflow-mcp"
    os.execv(str(executable), [str(executable), "run"])  # noqa: S606 -- fixed in-tree executable.


def dispatch(system: System, args: argparse.Namespace) -> None:
    if args.command == "preflight":
        preflight(system)
    elif args.command == "install":
        install(system, args.bundle)
    elif args.command == "upgrade":
        upgrade(system, args.bundle, args.was_active)
    elif args.command == "set-network":
        set_network(system, args)
    elif args.command == "configure-public-tls":
        configure_public_tls(system, args)
    elif args.command == "rollback":
        rollback(system, args.yes, args.preview)
    elif args.command == "status":
        status(system)
    elif args.command == "backup":
        sys.stdout.write(f"{backup(system)}\n")
    elif args.command == "check":
        service_check(system)
    elif args.command == "start":
        start_service(system)
    elif args.command == "uninstall":
        uninstall(system, args.yes)
    elif args.command == "boot-guard":
        boot_guard(system)
    elif args.command == "guarded-run":
        guarded_run(system)
    elif args.command == "admin-create":
        values = parse_env(system.read(system.p.etc / "server.env"))
        if not values.get("MCP_DB_PATH") or not values.get("MCP_SECRET_KEY"):
            raise DeployError("MCP_DB_PATH o MCP_SECRET_KEY no está configurado.")
        os.environ.update(values)
        interpreter = system.p.base / "current/venv/bin/python"
        os.execv(  # noqa: S606 -- fixed interpreter in the installed virtual environment.
            str(interpreter),
            [
                str(interpreter),
                "-m",
                "miautrix_itflow_mcp",
                "admin-create",
                args.username,
                args.email,
            ],
        )


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="mcp_deploy.py")
    root.add_argument("--dry-run", action="store_true")
    commands = root.add_subparsers(dest="command", required=True)
    for name in (
        "preflight",
        "start",
        "backup",
        "status",
        "check",
        "clear-interrupted",
        "boot-guard",
        "guarded-run",
    ):
        commands.add_parser(name)
    p = commands.add_parser("admin-create")
    p.add_argument("username")
    p.add_argument("email")
    p = commands.add_parser("install")
    p.add_argument("--bundle", type=Path, required=True)
    p = commands.add_parser("upgrade")
    p.add_argument("--bundle", type=Path, required=True)
    p = commands.add_parser("rollback")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--preview", action="store_true")
    p = commands.add_parser("uninstall")
    p.add_argument("--yes", action="store_true")
    p = commands.add_parser("set-network")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loopback", action="store_true")
    mode.add_argument("--bind")
    p.add_argument("--allowed-sources")
    p.add_argument("--cert")
    p.add_argument("--key")
    p = commands.add_parser("configure-public-tls")
    p.add_argument("--bind", required=True)
    p.add_argument("--allowed-sources", required=True)
    p.add_argument("--cert", type=Path, required=True)
    p.add_argument("--key", type=Path, required=True)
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
            "configure-public-tls",
            "start",
            "backup",
            "uninstall",
            "admin-create",
        }
        if args.command == "rollback" and args.preview:
            mutating = False
        if args.command == "clear-interrupted":
            require_root(system)
            with system.lock():
                system.clear_marker()
            return 0
        if mutating or args.command == "check":
            require_root(system)
        if mutating and args.command != "admin-create":
            if args.command == "install":
                verify_bundle(args.bundle)
                env = system.read(system.p.etc / "server.env")
                if not env:
                    env = system.read(args.bundle / "server.env.example")
                paths = isolation_paths(system, env)
            else:
                paths = isolation_paths(system)
            preflight(system, paths)
        elif args.command == "preflight":
            preflight(system)
        with system.lock() if mutating else contextlib.nullcontext():
            if mutating and args.command not in {"clear-interrupted", "admin-create"}:
                record = system.operation_record()
                active_start_with_pending_operation = (
                    args.command == "start" and system.active() and record is not None
                )
                if record is not None and not active_start_with_pending_operation:
                    recover_interrupted(system, args.command)
            if args.command == "install":
                digest = verify_bundle(args.bundle)
                rel = system.p.base / "releases" / f"release-{digest}"
                if (
                    rel.is_dir()
                    and (rel / "DIGEST").read_text().strip() == digest
                    and (system.p.base / "current").is_symlink()
                    and (system.p.base / "current").resolve() == rel
                    and system.p.unit.is_file()
                    and system.p.unit.read_bytes() == release_unit(system, rel)
                    and (system.p.etc / "server.env").is_file()
                    and (system.p.etc / "network.env").is_file()
                ):
                    sys.stdout.write(f"Instalación existente sin cambios: {rel}.\n")
                    return 0
            if mutating:
                if args.command == "set-network" and not args.loopback:
                    address = ipaddress.ip_address(args.bind)
                    if not address.is_private:
                        raise DeployError("Indique una IP privada para MCP_BIND.")
                    validate_bind_address(system, address)
                    validate_tls_material(system, args.bind, args.cert, args.key)
                if args.command == "configure-public-tls":
                    address = ipaddress.ip_address(args.bind)
                    if not address.is_private:
                        raise DeployError("Indique una IP privada para MCP_BIND.")
                    validate_bind_address(system, address)
            if args.command in {"install", "upgrade"}:
                target = release_name(args.bundle, verify_bundle(args.bundle))
                current_link = system.p.base / "current"
                previous = current_link.resolve().name if current_link.is_symlink() else None
                same_release_no_install_mutation = (
                    args.command == "upgrade"
                    and previous == target
                    and system.p.unit.is_file()
                    and system.p.isolation.is_file()
                    and (system.p.etc / "server.env").is_file()
                    and (system.p.etc / "network.env").is_file()
                )
                if args.command == "upgrade":
                    args.was_active = system.active()
                if not same_release_no_install_mutation:
                    was_active = args.was_active if args.command == "upgrade" else system.active()
                    system.mark(
                        args.command,
                        desired=target,
                        previous=previous,
                        was_active=was_active,
                    )
            if args.command == "uninstall" and args.yes:
                system.mark("uninstall", previous="installed", was_active=system.active())
            dispatch(system, args)
            if mutating and args.command in {"install", "upgrade", "rollback", "uninstall"}:
                system.clear_marker()
        return 0
    except BootGuardDenied as exc:
        sys.stderr.write(f"mcp_deploy: {exc}\n")
        return 78
    except (DeployError, OSError, ValueError, KeyboardInterrupt) as exc:
        sys.stderr.write(f"mcp_deploy: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
