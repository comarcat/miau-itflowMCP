#!/usr/bin/env python3
# ruff: noqa: T201
"""Exercise state changes immediately after the same-bundle HTTPS health probe."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import io
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

SERVICE = "miautrix-itflow-mcp.service"
HOST = "mcp-flow.miautrix.tech"
PORT = 8765


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, capture_output=True, text=True)  # noqa: S603


def wait_listener() -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if run(["systemctl", "is-active", SERVICE], check=False).stdout.strip() == "active":
            pid = run(
                ["systemctl", "show", "--property=MainPID", "--value", SERVICE]
            ).stdout.strip()
            listeners = run(["ss", "-H", "-ltnp"]).stdout
            if pid and f"pid={pid}," in listeners and ":8765" in listeners:
                return
        time.sleep(0.1)
    raise AssertionError("the test systemd unit did not own the port 8765 listener")


def verify_https(address: str) -> None:
    pem = Path("/etc/miautrix-itflow-mcp/tls/current/fullchain.pem").read_text()
    leaf = pem.split("-----END CERTIFICATE-----", maxsplit=1)[0] + "-----END CERTIFICATE-----\n"
    local = hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()
    context = ssl.create_default_context(cafile="/root/r10/tls/ca.crt")
    with (
        socket.create_connection((address, PORT), timeout=2) as raw,
        context.wrap_socket(raw, server_hostname=HOST) as tls,
    ):
        served = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
        tls.sendall(f"GET /healthz HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
        response = http.client.HTTPResponse(tls)
        response.begin()
        assert response.status == 200 and response.read() == b'{"status":"ok"}'
    assert local == served, "the listener certificate differs from the installed certificate"


def invoke(module, bundle: Path) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        status = module.main(["upgrade", "--bundle", str(bundle)])
    return status, stdout.getvalue(), stderr.getvalue()


def main() -> None:
    if socket.gethostname() != "miau-itflow-test" or os.geteuid() != 0:
        raise SystemExit("Refusing: run only as root inside miau-itflow-test.")
    bundle = Path(sys.argv[1]).resolve()
    spec = importlib.util.spec_from_file_location("round12_mcp_deploy", bundle / "mcp_deploy.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    address = (
        run(["ip", "-4", "-o", "addr", "show", "dev", "eth0", "scope", "global"])
        .stdout.split()[3]
        .split("/")[0]
    )
    wait_listener()
    verify_https(address)

    # The initial intent is active. Stop only after the real HTTPS health probe succeeds.
    real_health = module.System.health
    fired = False

    def stop_after_probe(system, env_file=None):
        nonlocal fired
        real_health(system, env_file)
        if not fired:
            fired = True
            run(["systemctl", "stop", SERVICE])

    module.System.health = stop_after_probe
    status, output, errors = invoke(module, bundle)
    assert fired and status != 0 and "estado real del servicio" in errors
    assert "Upgrade completado:" not in output and "servicio=activo" not in output
    assert run(["systemctl", "is-active", SERVICE], check=False).stdout.strip() != "active"
    module.System.health = real_health
    run(["systemctl", "start", SERVICE])
    wait_listener()
    verify_https(address)
    print("PASS active-to-stopped after HTTPS probe was rejected without an active announcement")

    # The initial intent is stopped. Start at the final read and reject stale stopped output.
    run(["systemctl", "stop", SERVICE])
    real_active = module.System.active
    active_reads = 0

    def start_before_final_read(system):
        nonlocal active_reads
        active_reads += 1
        if active_reads == 3:
            run(["systemctl", "start", SERVICE])
            wait_listener()
        return real_active(system)

    module.System.active = start_before_final_read
    status, output, errors = invoke(module, bundle)
    module.System.active = real_active
    assert active_reads >= 2 and status != 0 and "estado real del servicio" in errors
    assert "Upgrade completado:" not in output and "servicio=detenido" not in output
    wait_listener()
    verify_https(address)
    print("PASS stopped-to-active before final status was rejected without a stopped announcement")

    # ERR-040: the initial active sample still controls intent across a later stop.
    run(["systemctl", "start", SERVICE])
    wait_listener()
    real_active = module.System.active
    active_reads = 0

    def stop_after_initial_read(system):
        nonlocal active_reads
        active_reads += 1
        result = real_active(system)
        if active_reads == 1:
            run(["systemctl", "stop", SERVICE])
        return result

    module.System.active = stop_after_initial_read
    status, output, errors = invoke(module, bundle)
    module.System.active = real_active
    assert status != 0 and "estado real del servicio" in errors
    assert "Upgrade completado:" not in output
    print("PASS ERR-040 initial active sample remained the intent when the unit stopped afterward")


if __name__ == "__main__":
    main()
