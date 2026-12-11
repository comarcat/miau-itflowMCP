#!/usr/bin/env python3
"""Run state-database operations as the unprivileged service account."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from pathlib import Path

_BACKUP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.sqlite3\Z")
_HASH_CHUNK_SIZE = 1024 * 1024


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _state_paths(state_dir: Path, database: Path) -> tuple[Path, Path]:
    state = state_dir.absolute()
    db = Path(os.path.normpath(str(database.absolute())))
    if db == state or state not in db.parents:
        raise ValueError("Database path must be inside the state directory.")
    if state.is_symlink() or not state.is_dir():
        raise ValueError("State directory is not a real directory.")
    for parent in db.parents:
        if parent == state:
            break
        if parent.is_symlink() or not parent.is_dir():
            raise ValueError("Database parent must be a real directory.")
    backups = state / "backups"
    if backups.exists() and (backups.is_symlink() or not backups.is_dir()):
        raise ValueError("Backup directory is not a real directory.")
    return state, db


def _regular_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Database paths must be regular files, not links or special files.")
    return True


def _open_database(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if not _regular_file(path):
        raise FileNotFoundError(path.name)
    if readonly:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return sqlite3.connect(path)


def _schema(database: Path) -> int | None:
    if not _regular_file(database):
        return None
    with contextlib.closing(_open_database(database, readonly=True)) as connection:
        row = connection.execute("PRAGMA user_version").fetchone()
    if row is None:
        raise ValueError("Could not read schema version.")
    return int(row[0])


def _integrity(path: Path) -> None:
    with contextlib.closing(_open_database(path, readonly=True)) as connection:
        result = connection.execute("PRAGMA integrity_check").fetchone()
    if result != ("ok",):
        raise ValueError("SQLite integrity check failed.")


def _backup(state: Path, database: Path, name: str) -> dict[str, object]:
    if not _BACKUP_NAME.fullmatch(name):
        raise ValueError("Unsafe backup name.")
    source_schema = _schema(database)
    if source_schema is None:
        return {"missing": True}
    backups = state / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    os.chmod(backups, 0o700)
    destination = backups / name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(name)
    fd, temp_name = tempfile.mkstemp(prefix=f".{name}.", dir=backups)
    os.close(fd)
    temp = Path(temp_name)
    try:
        with (
            contextlib.closing(_open_database(database, readonly=True)) as source,
            contextlib.closing(sqlite3.connect(temp)) as target,
        ):
            source.backup(target)
        os.chmod(temp, 0o600)
        _integrity(temp)
        digest = _sha256_file(temp)
        os.replace(temp, destination)
        os.chmod(destination, 0o600)
        return {"missing": False, "name": name, "schema": source_schema, "sha256": digest}
    finally:
        temp.unlink(missing_ok=True)


def _checked_backup(state: Path, name: str, digest: str) -> Path:
    if not _BACKUP_NAME.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid backup identity.")
    path = state / "backups" / name
    if not _regular_file(path):
        raise FileNotFoundError(name)
    actual = _sha256_file(path)
    if actual != digest:
        raise ValueError("Backup checksum mismatch.")
    _integrity(path)
    return path


def _restore(state: Path, database: Path, name: str, digest: str) -> None:
    backup = _checked_backup(state, name, digest)
    if database.is_symlink():
        raise ValueError("Database path must not be a symlink.")
    fd, temp_name = tempfile.mkstemp(prefix=f".{database.name}.restore.", dir=state)
    os.close(fd)
    temp = Path(temp_name)
    try:
        with (
            contextlib.closing(_open_database(backup, readonly=True)) as source,
            contextlib.closing(sqlite3.connect(temp)) as target,
        ):
            source.backup(target)
        os.chmod(temp, 0o600)
        _integrity(temp)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{database}{suffix}")
            if sidecar.exists() or sidecar.is_symlink():
                if sidecar.is_symlink() or not sidecar.is_file():
                    raise ValueError("SQLite sidecars must be regular files.")
                sidecar.unlink()
        os.replace(temp, database)
        os.chmod(database, 0o600)
    finally:
        temp.unlink(missing_ok=True)


def _delete(state: Path, name: str, digest: str | None) -> None:
    if digest is None:
        if not _BACKUP_NAME.fullmatch(name):
            raise ValueError("Unsafe backup name.")
        path = state / "backups" / name
        if not _regular_file(path):
            return
    else:
        path = _checked_backup(state, name, digest)
    path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "operation",
        choices=(
            "init",
            "remove-empty",
            "list",
            "schema",
            "backup",
            "restore",
            "delete",
            "integrity",
        ),
    )
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--sha256")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        state = args.state_dir.absolute()
        database = args.database.absolute() if args.database is not None else None
        if args.operation == "init":
            if state.is_symlink() or not state.is_dir():
                raise ValueError("State directory is not a real directory.")
            backups = state / "backups"
            if backups.exists() and backups.is_symlink():
                raise ValueError("Backup directory must not be a symlink.")
            backups.mkdir(mode=0o700, exist_ok=True)
            os.chmod(backups, 0o700)
            print(json.dumps({"initialized": True}))  # noqa: T201 -- machine-readable helper response.
            return 0
        if args.operation == "remove-empty":
            backups = state / "backups"
            if backups.exists():
                if backups.is_symlink() or not backups.is_dir():
                    raise ValueError("Backup directory must not be a symlink.")
                backups.rmdir()
            print(json.dumps({"removed": True}))  # noqa: T201 -- machine-readable helper response.
            return 0
        if args.operation == "list":
            backups = state / "backups"
            if backups.exists() and (backups.is_symlink() or not backups.is_dir()):
                raise ValueError("Backup directory is not a real directory.")
            names = (
                sorted(
                    (path.name for path in backups.glob("*.sqlite3") if _regular_file(path)),
                    key=lambda name: (backups / name).stat().st_mtime,
                    reverse=True,
                )
                if backups.exists()
                else []
            )
            print(json.dumps({"backups": names}))  # noqa: T201 -- machine-readable helper response.
            return 0
        if database is None:
            raise ValueError("Database path is required.")
        state, database = _state_paths(state, database)
        if args.operation == "schema":
            print(json.dumps({"schema": _schema(database)}))  # noqa: T201 -- machine-readable helper response.
        elif args.operation == "integrity":
            if _schema(database) is None:
                print(json.dumps({"missing": True}))  # noqa: T201 -- machine-readable helper response.
            else:
                _integrity(database)
                print(json.dumps({"integrity": "ok"}))  # noqa: T201 -- machine-readable helper response.
        elif args.operation == "backup":
            if args.name is None:
                raise ValueError("Backup name is required.")
            print(json.dumps(_backup(state, database, args.name), sort_keys=True))  # noqa: T201 -- machine-readable helper response.
        elif args.operation == "restore":
            if args.name is None:
                raise ValueError("Backup name is required.")
            _restore(state, database, args.name, args.sha256)
            print(json.dumps({"restored": True}))  # noqa: T201 -- machine-readable helper response.
        elif args.operation == "delete":
            if args.name is None:
                raise ValueError("Backup name is required.")
            _delete(state, args.name, args.sha256)
            print(json.dumps({"deleted": True}))  # noqa: T201 -- machine-readable helper response.
    except (OSError, ValueError, sqlite3.Error) as exc:
        import sys

        print(f"database helper: {exc}", file=sys.stderr)  # noqa: T201 -- concise operator error.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
