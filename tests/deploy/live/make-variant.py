#!/usr/bin/env python3
"""Create failure-only test wheels by changing the real assembled wheel."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import shutil
import sys
import zipfile
from pathlib import Path


def update_record(files: dict[str, bytes]) -> None:
    record_name = next(name for name in files if name.endswith(".dist-info/RECORD"))
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for name, content in sorted(files.items()):
        if name == record_name:
            writer.writerow((name, "", ""))
            continue
        encoded_hash = base64.urlsafe_b64encode(hashlib.sha256(content).digest())
        digest = "sha256=" + encoded_hash.decode("ascii").rstrip("=")
        writer.writerow((name, digest, str(len(content))))
    files[record_name] = output.getvalue().encode("utf-8")


def mutate_wheel(path: Path, variant: str) -> None:
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(path) as archive:
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    for info, content in entries:
        name = info.filename
        newline = "\r\n" if b"\r\n" in content else "\n"
        if name == "miautrix_itflow_mcp/__main__.py" and variant == "crash":
            marker = f"    args = _parser().parse_args(){newline}".encode()
            failure = (f'    if args.command == "run":{newline}        return 1{newline}').encode()
            if marker not in content:
                raise ValueError("Could not find the entrypoint marker in the assembled wheel.")
            content = content.replace(marker, marker + failure, 1)
        if name == "miautrix_itflow_mcp/server.py" and variant in {
            "health-fail",
            "migration-fail",
        }:
            healthy = f'    return JSONResponse({{"status": "ok"}}){newline}'.encode()
            failing = (
                f'    return JSONResponse({{"status": "failed"}}, status_code=503){newline}'
            ).encode()
            if healthy not in content:
                raise ValueError("Could not find the health route in the assembled wheel.")
            content = content.replace(healthy, failing, 1)
        files[name] = content

    if variant in {"migration-fail", "migration-success"}:
        files["miautrix_itflow_mcp/storage/migrations/002_live_test.sql"] = (
            b"CREATE TABLE live_test_upgrade (value TEXT NOT NULL);\n"
        )

    update_record(files)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for info, _ in entries:
            archive.writestr(info, files[info.filename])
        if variant in {"migration-fail", "migration-success"}:
            archive.writestr(
                "miautrix_itflow_mcp/storage/migrations/002_live_test.sql",
                files["miautrix_itflow_mcp/storage/migrations/002_live_test.sql"],
            )


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("Usage: make-variant.py SOURCE_BUNDLE OUTPUT_BUNDLE VARIANT")
    source = Path(sys.argv[1])
    output = Path(sys.argv[2])
    variant = sys.argv[3]
    if variant not in {"crash", "health-fail", "migration-fail", "migration-success"}:
        raise SystemExit(f"Unknown wheel variant: {variant}")
    shutil.copytree(source, output)
    wheel = next(output.glob("miautrix_itflow_mcp-*.whl"))
    mutate_wheel(wheel, variant)
    (output / "TARGET").write_text(f"python=3.13\narchitecture=x86_64\nvariant={variant}\n")
    sys.stdout.write(f"Built real-wheel test variant {variant} at {output}.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
