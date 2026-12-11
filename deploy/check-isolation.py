#!/usr/bin/python3
"""Fail closed when this service can see ITFlow or a MariaDB socket."""

import os
import socket
import sys

config = os.environ.get("WEB_CONFIG_FILE", "")
uploads = os.environ.get("WEB_UPLOADS_DIR", "")
socket_dir = os.environ.get("MARIADB_SOCKET_DIR", "")
if not config or not uploads or not socket_dir:
    sys.stderr.write("Isolation paths are not configured.\n")
    raise SystemExit(1)
try:
    with open(config, "rb"):
        sys.stderr.write("ITFlow config.php is readable.\n")
        raise SystemExit(1)
except (PermissionError, FileNotFoundError):
    pass
try:
    os.listdir(uploads)
    sys.stderr.write("ITFlow uploads are listable.\n")
    raise SystemExit(1)
except (PermissionError, FileNotFoundError):
    pass
try:
    names = os.listdir(socket_dir)
except (PermissionError, FileNotFoundError):
    names = []
for name in names:
    path = os.path.join(socket_dir, name)
    if not os.path.exists(path):
        continue
    if not socket.socket(socket.AF_UNIX).connect_ex(path):
        sys.stderr.write("A MariaDB socket is reachable.\n")
        raise SystemExit(1)
