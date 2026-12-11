#!/usr/bin/python3
"""Refuse startup unless systemd hides the configured ITFlow and MariaDB paths."""

import os
import socket
import sys


def fail(reason: str) -> None:
    sys.stderr.write(f"Isolation check failed: {reason}.\n")
    raise SystemExit(1)


config = os.environ.get("WEB_CONFIG_FILE", "")
uploads = os.environ.get("WEB_UPLOADS_DIR", "")
socket_dir = os.environ.get("MARIADB_SOCKET_DIR", "")
if not config or not uploads or not socket_dir:
    fail("server.env isolation paths are missing")

if os.path.exists(config):
    try:
        with open(config, "rb"):
            fail("ITFlow config.php is visible and readable")
    except PermissionError:
        fail("ITFlow config.php is visible in the service namespace")

if os.path.exists(uploads):
    try:
        os.listdir(uploads)
    except PermissionError:
        fail("ITFlow uploads are visible in the service namespace")
    fail("ITFlow uploads are visible and listable")

if os.path.exists(socket_dir):
    try:
        names = os.listdir(socket_dir)
    except PermissionError:
        fail("MariaDB socket directory is visible in the service namespace")
    for name in names:
        path = os.path.join(socket_dir, name)
        connection = socket.socket(socket.AF_UNIX)
        try:
            if connection.connect_ex(path) == 0:
                fail("a MariaDB socket accepted a connection")
        finally:
            connection.close()
    fail("MariaDB socket directory is visible in the service namespace")
