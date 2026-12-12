#!/usr/bin/env python3
"""Run twenty live upgrade/rollback cycles in the disposable WSL test distro."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import io
import itertools
import json
import os
import shutil
import socket
import ssl
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

SERVICE = "miautrix-itflow-mcp.service"
HOST = "mcp-flow.miautrix.tech"
PORT = 8765
INTERVAL = 0.1


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=check, capture_output=True, text=True)  # noqa: S603


def make_variant(source: Path, destination: Path, cycle: int) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)
    target = source.joinpath("TARGET").read_text()
    destination.joinpath("TARGET").write_text(
        target.rstrip() + f"\nvariant=round10-cycle-{cycle:02d}\n"
    )
    entries: list[str] = []
    for line in source.joinpath("SHA256SUMS").read_text().splitlines():
        name = line[66:]
        digest = hashlib.sha256(destination.joinpath(name).read_bytes()).hexdigest()
        entries.append(f"{digest}  {name}")
    destination.joinpath("SHA256SUMS").write_text("\n".join(entries) + "\n")


def current_release() -> str:
    return os.readlink("/opt/miautrix-itflow-mcp/current")


def listener_is_unit() -> bool:
    state = run(["systemctl", "is-active", SERVICE], check=False)
    if state.stdout.strip() != "active":
        return False
    pid = run(["systemctl", "show", "--property=MainPID", "--value", SERVICE]).stdout.strip()
    listeners = run(["ss", "-H", "-ltnp"]).stdout
    return bool(pid and f"pid={pid}," in listeners and ":8765" in listeners)


def wait_listener(timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if listener_is_unit():
            return
        time.sleep(0.1)
    raise AssertionError("the test systemd unit does not own the port 8765 listener")


def certificate_fingerprints(address: str) -> tuple[str, str]:
    local = run(
        [
            "openssl",
            "x509",
            "-in",
            "/etc/miautrix-itflow-mcp/tls/current/fullchain.pem",
            "-noout",
            "-fingerprint",
            "-sha256",
        ]
    ).stdout.strip()
    served = run(
        [
            "bash",
            "-lc",
            f"timeout 3 openssl s_client -connect {address}:8765 "
            f"-servername {HOST} </dev/null 2>/dev/null | "
            "openssl x509 -noout -fingerprint -sha256",
        ]
    ).stdout.strip()
    return local, served


def health_probe(context: ssl.SSLContext, address: str) -> bool:
    class PinnedHTTPSConnection(http.client.HTTPSConnection):
        def connect(self) -> None:
            raw = socket.create_connection((address, PORT), timeout=0.8)
            self.sock = context.wrap_socket(raw, server_hostname=HOST)

    try:
        connection = PinnedHTTPSConnection(HOST, PORT, context=context, timeout=0.8)
        connection.request("GET", "/healthz", headers={"Host": HOST})
        response = connection.getresponse()
        ok = response.status == 200 and response.read() == b'{"status":"ok"}'
        connection.close()
        return ok
    except (OSError, ssl.SSLError, http.client.HTTPException):
        return False


def main() -> None:
    if socket.gethostname() != "miau-itflow-test" or os.geteuid() != 0:
        raise SystemExit("Refusing: run only as root inside miau-itflow-test.")
    bundle = Path(sys.argv[1]).resolve()
    address = (
        run(["ip", "-4", "-o", "addr", "show", "dev", "eth0", "scope", "global"])
        .stdout.split()[3]
        .split("/")[0]
    )
    module_spec = importlib.util.spec_from_file_location(
        "round10_mcp_deploy", bundle / "mcp_deploy.py"
    )
    assert module_spec and module_spec.loader
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[module_spec.name] = module
    module_spec.loader.exec_module(module)
    assert module.verify_bundle(bundle)
    assert len((bundle / "SHA256SUMS").read_text().splitlines()) == 39

    wait_listener()
    local_fp, served_fp = certificate_fingerprints(address)
    assert local_fp == served_fp, (
        "port 8765 is serving a certificate different from the test unit's link"
    )
    ca_file = "/root/r10/tls/ca.crt"
    context = ssl.create_default_context(cafile=ca_file)
    assert health_probe(context, address), "HTTPS health failed before the upgrade cycles"
    initial_release = current_release()

    cycles_dir = Path("/root/r10/cycles")
    cycles_dir.mkdir(parents=True, exist_ok=True)
    variant = cycles_dir / "bundle"
    reports: list[dict[str, object]] = []
    probe_samples: list[tuple[float, bool]] = []
    measured_probe_start = 0
    probe_stop = threading.Event()
    probe_thread: threading.Thread | None = None

    def probe_loop() -> None:
        deadline = time.monotonic()
        while not probe_stop.is_set():
            sample_at = time.monotonic()
            probe_samples.append((sample_at, health_probe(context, address)))
            deadline += INTERVAL
            probe_stop.wait(max(0.0, deadline - time.monotonic()))

    original_active = module.System.active
    forced_states: list[bool] = []

    for cycle in range(1, 21):
        make_variant(bundle, variant, cycle)
        assert module.verify_bundle(variant)
        previous = current_release()
        output = io.StringIO()
        errors = io.StringIO()

        if cycle == 2:
            probe_thread = threading.Thread(target=probe_loop, daemon=True)
            probe_thread.start()
            deadline = time.monotonic() + 5
            while sum(ok for _, ok in probe_samples) < 5 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert sum(ok for _, ok in probe_samples) >= 5, (
                "100 ms probes did not establish a healthy baseline"
            )
            measured_probe_start = len(probe_samples)

        if cycle == 1:

            def stop_after_first_state_sample(system) -> bool:
                state = original_active(system)
                forced_states.append(state)
                if len(forced_states) == 1 and state:
                    run(["systemctl", "stop", SERVICE])
                    print(  # noqa: T201
                        "Forced transition: stopped the unit immediately after "
                        "the initial active-state sample."
                    )
                return state

            module.System.active = stop_after_first_state_sample

        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            upgrade_status = module.main(["upgrade", "--bundle", str(variant)])

        if cycle == 1:
            module.System.active = original_active
            assert forced_states and forced_states[0] is True
            assert all(forced_states), (
                f"upgrade re-sampled an inactive unit before recovery: {forced_states}"
            )

        upgrade_output = output.getvalue()
        assert upgrade_status == 0, (
            f"cycle {cycle} upgrade returned {upgrade_status}: {errors.getvalue()}"
        )
        expected_release = f"release-{module.verify_bundle(variant)}"
        assert Path(current_release()).name == expected_release
        assert f"Upgrade completado: {expected_release}; servicio=activo." in upgrade_output
        wait_listener()
        assert health_probe(context, address), f"cycle {cycle} upgrade did not leave HTTPS healthy"

        if cycle == 2:
            time.sleep(1)
            probe_stop.set()
            assert probe_thread
            probe_thread.join(timeout=3)
            failures = [
                index
                for index, (_, ok) in enumerate(
                    probe_samples[measured_probe_start:], measured_probe_start
                )
                if not ok
            ]
            first_gap: float | None = None
            failed_probes = 0
            if failures:
                first_failure = failures[0]
                next_success = next(
                    (
                        i
                        for i in range(first_failure + 1, len(probe_samples))
                        if probe_samples[i][1]
                    ),
                    None,
                )
                if next_success is not None:
                    first_gap = probe_samples[next_success][0] - probe_samples[first_failure][0]
                    failed_probes = next_success - first_failure
            observed_intervals = [
                right[0] - left[0] for left, right in itertools.pairwise(probe_samples)
            ]
            reports.append(
                {
                    "probe_count": len(probe_samples),
                    "failed_probes": len(failures),
                    "gap_failed_to_success_seconds": first_gap,
                    "median_probe_interval_seconds": statistics.median(observed_intervals),
                    "failed_samples_in_gap": failed_probes,
                }
            )

        rollback_status = module.main(["rollback"])
        assert rollback_status == 0, f"cycle {cycle} rollback returned {rollback_status}"
        assert current_release() == previous
        wait_listener()
        local_fp, served_fp = certificate_fingerprints(address)
        assert local_fp == served_fp, (
            f"cycle {cycle} rollback served another distro's TLS certificate"
        )
        assert health_probe(context, address), f"cycle {cycle} rollback left HTTPS unhealthy"
        reports.append(
            {
                "cycle": cycle,
                "forced_transition": cycle == 1,
                "upgrade_status": upgrade_status,
                "rollback_status": rollback_status,
                "active": True,
                "listener_verified": True,
                "release_after_rollback": current_release(),
            }
        )
        print(  # noqa: T201
            f"Cycle {cycle:02d}/20: upgrade and rollback returned 0; "
            "service active; HTTPS listener and certificate verified."
        )

    if probe_thread and probe_thread.is_alive():
        probe_stop.set()
        probe_thread.join(timeout=3)
    assert current_release() == initial_release
    print(  # noqa: T201
        "C2 forced transition: one initial sample; unit stopped after it; "
        "upgrade returned 0 with service active."
    )
    print(  # noqa: T201
        "C2 completed 20 live upgrade/rollback cycles with active service "
        "and verified HTTPS after each."
    )
    if probe_samples:
        metrics = next(report for report in reports if "probe_count" in report)
        print("Nominal upgrade 100 ms probe metrics: " + json.dumps(metrics, sort_keys=True))  # noqa: T201
        Path("/root/r10/c2-100ms-probes.json").write_text(
            json.dumps(
                {"samples": [[at, ok] for at, ok in probe_samples], "metrics": metrics}, indent=2
            )
            + "\n"
        )
    Path("/root/r10/c2-cycles.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
