#!/usr/bin/python3
"""Refuse startup unless systemd hides the configured ITFlow and MariaDB paths."""

import errno
import os
import socket
import stat
import sys


def fail(reason: str) -> None:
    sys.stderr.write(f"Isolation check failed: {reason}.\n")
    raise SystemExit(1)


def configured_path(name: str) -> str:
    path = os.environ.get(name, "")
    if (
        not path
        or not os.path.isabs(path)
        or ".." in path.split(os.sep)
        or not all(part and part not in {".", ".."} for part in path.split(os.sep)[1:])
    ):
        fail(f"{name} is missing or invalid")
    return path


def hidden(path: str) -> bool:
    """Return true only when the configured path exists but access is denied."""
    try:
        os.stat(path)
    except PermissionError:
        return True
    except FileNotFoundError:
        fail(f"configured isolation path does not exist: {path}")
    except OSError as exc:
        if exc.errno == errno.EACCES:
            return True
        fail(f"cannot inspect configured isolation path: {path}")
    return False


config = configured_path("WEB_CONFIG_FILE")
uploads = configured_path("WEB_UPLOADS_DIR")
socket_dir = configured_path("MARIADB_SOCKET_DIR")

if not hidden(config):
    try:
        with open(config, "rb"):
            fail("ITFlow config.php is readable in the service namespace")
    except PermissionError:
        pass
    except FileNotFoundError:
        fail("configured ITFlow config.php does not exist")

if not hidden(uploads):
    try:
        os.listdir(uploads)
    except PermissionError:
        pass
    except FileNotFoundError:
        fail("configured ITFlow uploads directory does not exist")
    else:
        fail("ITFlow uploads are listable in the service namespace")

if not hidden(socket_dir):
    try:
        names = os.listdir(socket_dir)
    except PermissionError:
        names = None
    except FileNotFoundError:
        fail("configured MariaDB socket directory does not exist")
    if names is not None:
        for name in names:
            path = os.path.join(socket_dir, name)
            try:
                if not stat.S_ISSOCK(os.stat(path).st_mode):
                    continue
            except (FileNotFoundError, PermissionError):
                continue
            connection = socket.socket(socket.AF_UNIX)
            try:
                if connection.connect_ex(path) == 0:
                    fail("a MariaDB socket accepted a connection")
            finally:
                connection.close()
        fail("MariaDB socket directory is visible in the service namespace")
