#!/usr/bin/python3
"""Fail closed when this service can see ITFlow or a MariaDB socket."""

import os
import socket
import sys

config = os.environ.get("MCP_ITFLOW_CONFIG_FILE", "")
uploads = os.environ.get("MCP_ITFLOW_UPLOADS_DIR", "")
socket_dir = os.environ.get("MCP_MARIADB_SOCKET_DIR", "/run/mysqld")
if not config or not uploads or not socket_dir:
    sys.stderr.write("Isolation paths are not configured.\n")
    raise SystemExit(1)
for path in (config, uploads, socket_dir):
    if not os.path.exists(path):
        sys.stderr.write("A configured isolation path does not exist.\n")
        raise SystemExit(1)
try:
    with open(config, "rb"):
        raise SystemExit("ITFlow config.php is readable.")
except PermissionError:
    pass
try:
    os.listdir(uploads)
    raise SystemExit("ITFlow uploads are listable.")
except PermissionError:
    pass
for name in os.listdir(socket_dir):
    path = os.path.join(socket_dir, name)
    if not os.path.exists(path):
        continue
    if not socket.socket(socket.AF_UNIX).connect_ex(path):
        raise SystemExit("A MariaDB socket is reachable.")
