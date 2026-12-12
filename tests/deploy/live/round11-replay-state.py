#!/usr/bin/env python3
"""Verify same-bundle upgrade state reporting in the disposable WSL test distro."""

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


def listener_pid() -> str:
    pid = run(["systemctl", "show", "--property=MainPID", "--value", SERVICE]).stdout.strip()
    listeners = run(["ss", "-H", "-ltnp"]).stdout
    assert pid and f"pid={pid}," in listeners and ":8765" in listeners, (
        "the test unit does not own the port 8765 listener"
    )
    return pid


def wait_listener(timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if run(["systemctl", "is-active", SERVICE], check=False).stdout.strip() == "active":
            try:
                return listener_pid()
            except AssertionError:
                pass
        time.sleep(0.1)
    raise AssertionError("the test unit did not own the listener before timeout")


def fingerprints(address: str) -> tuple[str, str]:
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
    assert local == served, "the service did not serve the installed TLS certificate"
    return local, served


def invoke(module, bundle: Path) -> tuple[int, str, str]:
    output = io.StringIO()
    errors = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        status = module.main(["upgrade", "--bundle", str(bundle)])
    return status, output.getvalue(), errors.getvalue()


def transition(module, bundle: Path, *, start_after_schema: bool) -> tuple[int, str, str]:
    original_database_helper = module.database_helper
    triggered = False

    def database_helper(system, release, mode, database, *args):
        nonlocal triggered
        result = original_database_helper(system, release, mode, database, *args)
        if mode == "schema" and not triggered:
            triggered = True
            run(["systemctl", "start" if start_after_schema else "stop", SERVICE])
            if start_after_schema:
                wait_listener()
        return result

    module.database_helper = database_helper
    try:
        result = invoke(module, bundle)
    finally:
        module.database_helper = original_database_helper
    assert triggered, "the state transition was not injected after the schema check"
    return result


def main() -> None:
    if socket.gethostname() != "miau-itflow-test" or os.geteuid() != 0:
        raise SystemExit("Refusing: run only as root inside miau-itflow-test.")
    bundle = Path(sys.argv[1]).resolve()
    sys.dont_write_bytecode = True
    module_spec = importlib.util.spec_from_file_location(
        "round11_mcp_deploy", bundle / "mcp_deploy.py"
    )
    assert module_spec and module_spec.loader
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = module
    module_spec.loader.exec_module(module)
    assert module.verify_bundle(bundle)

    address = (
        run(["ip", "-4", "-o", "addr", "show", "dev", "eth0", "scope", "global"])
        .stdout.split()[3]
        .split("/")[0]
    )
    wait_listener()
    fingerprints(address)

    # C2 inverse transition: start active, then stop after schema verification.
    run(["systemctl", "start", SERVICE])
    status, _, errors = transition(module, bundle, start_after_schema=False)
    assert status != 0 and "estado real del servicio" in errors
    assert run(["systemctl", "is-active", SERVICE], check=False).stdout.strip() != "active"
    run(["systemctl", "start", SERVICE])
    wait_listener()

    # ERR-041 inverse transition: start stopped, then start after schema verification.
    run(["systemctl", "stop", SERVICE])
    status, output, errors = transition(module, bundle, start_after_schema=True)
    assert status != 0 and "estado real del servicio" in errors
    assert "Upgrade completado:" not in output and "servicio=detenido" not in output
    wait_listener()
    fingerprints(address)
    print(  # noqa: T201
        "PASS inverse transition: initially stopped, active at return, "
        "no stale success announcement"
    )
    print(  # noqa: T201
        "PASS C2 transition: initially active, stopped before return, command rejected"
    )

    # Twenty retries against the now-converged identical bundle.
    for attempt in range(1, 21):
        status, output, errors = invoke(module, bundle)
        assert status == 0, f"retry {attempt} returned {status}: {errors}"
        assert "Upgrade completado:" in output and "; servicio=activo." in output
        wait_listener()
        fingerprints(address)
        print(  # noqa: T201
            f"Same-bundle retry {attempt:02d}/20: active state and HTTPS certificate verified."
        )


if __name__ == "__main__":
    main()
