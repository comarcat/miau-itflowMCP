#!/usr/bin/env bash
set -euo pipefail

OUT=''; ARCH=x86_64
while (($#)); do
  case "$1" in
    --output) (($# >= 2)) || { echo 'Missing output directory.' >&2; exit 2; }; OUT=$2; shift 2 ;;
    --arch) (($# >= 2)) || { echo 'Missing architecture.' >&2; exit 2; }; ARCH=$2; shift 2 ;;
    -h|--help) echo 'Usage: assemble-release.sh --output GIT_IGNORED_DIR [--arch x86_64|aarch64]'; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$OUT" ]] || { echo 'Usage: assemble-release.sh --output GIT_IGNORED_DIR [--arch x86_64|aarch64]' >&2; exit 2; }
[[ "$ARCH" == x86_64 || "$ARCH" == aarch64 ]] || { echo 'Architecture must be x86_64 or aarch64.' >&2; exit 2; }
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UV=uv
if ! command -v "$UV" >/dev/null 2>&1; then UV=uv.exe; fi
command -v "$UV" >/dev/null 2>&1 || { echo 'uv is required on the development machine.' >&2; exit 1; }
OUT=$(realpath -m "$OUT")
case "$OUT/" in "$ROOT"/dist/*) ;; *) echo 'Output must be under the repository dist/ directory, which is ignored by git.' >&2; exit 1;; esac
mkdir -p "$OUT"
[[ -z "$(find "$OUT" -mindepth 1 -maxdepth 1 -print -quit)" ]] || { echo 'Output directory must be empty.' >&2; exit 1; }
mkdir -p "$OUT/deploy"
TMP=$(mktemp -d)
trap 'rm -rf -- "$TMP"' EXIT
"$UV" -q export --locked --no-dev --no-emit-project --format requirements-txt --output-file "$OUT/deploy/requirements.txt"
UV_LINK_MODE=copy "$UV" build --wheel --out-dir "$OUT/deploy" "$ROOT"
case "$ARCH" in
  x86_64) PLATFORMS=(manylinux_2_17_x86_64 manylinux2014_x86_64) ;;
  aarch64) PLATFORMS=(manylinux_2_17_aarch64 manylinux2014_aarch64) ;;
esac
platform_args=(); for platform in "${PLATFORMS[@]}"; do platform_args+=(--platform "$platform"); done
cat > "$TMP/filter_requirements.py" <<'PY'
from pathlib import Path
import sys

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.markers import default_environment

source, destination, machine = sys.argv[1:]
target = default_environment()
target.update({
    "implementation_name": "cpython",
    "platform_machine": machine,
    "platform_python_implementation": "CPython",
    "platform_release": "6.12.0",
    "platform_system": "Linux",
    "platform_version": "#1 SMP PREEMPT_DYNAMIC",
    "implementation_version": "3.13.5",
    "python_full_version": "3.13.5",
    "python_version": "3.13",
    "sys_platform": "linux",
    "os_name": "posix",
})
lines = Path(source).read_text(encoding="utf-8").splitlines()
blocks = []
block = []
for line in lines:
    if not block and (not line.strip() or line.lstrip().startswith("#")):
        continue
    if line.lstrip().startswith("#"):
        continue
    block.append(line)
    if not line.rstrip().endswith("\\"):
        blocks.append(block)
        block = []
if block:
    raise SystemExit("Malformed continuation in uv-exported requirements.")
selected = []
for entry in blocks:
    header = entry[0].rstrip().removesuffix("\\").strip()
    requirement = Requirement(header)
    if requirement.marker is None or requirement.marker.evaluate(target):
        selected.extend(entry)
Path(destination).write_text("\n".join(selected) + "\n", encoding="utf-8")
PY
"$UV" run --no-project --with pip==24.3.1 python "$TMP/filter_requirements.py" \
  "$OUT/deploy/requirements.txt" "$TMP/target-requirements.txt" "$ARCH"
UV_LINK_MODE=copy "$UV" run --no-project --with pip==24.3.1 python -m pip download \
  --isolated --index-url https://pypi.org/simple --dest "$TMP/wheelhouse" \
  --require-hashes --only-binary=:all: --no-deps \
  --python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none \
  "${platform_args[@]}" -r "$TMP/target-requirements.txt"
[[ -n "$(find "$TMP/wheelhouse" -maxdepth 1 -name '*.whl' -print -quit)" ]] || { echo 'No target wheels downloaded.' >&2; exit 1; }
mv "$TMP/wheelhouse" "$OUT/deploy/wheelhouse"
rm -f -- "$OUT/deploy/.gitignore"
cp "$ROOT/deploy/mcp_deploy.py" "$ROOT/deploy/database_helper.py" \
  "$ROOT/deploy/check-isolation.py" "$OUT/deploy/"
cat > "$OUT/deploy/server.env.example" <<'ENV'
ITFLOW_BASE_URL=http://127.0.0.1
ITFLOW_HOST_HEADER=flow.miautrix.tech
ITFLOW_API_KEY_FILE=/var/lib/miautrix-itflow-mcp/itflow-api-key
ITFLOW_CA_FILE=
ITFLOW_TIMEOUT_SECONDS=20
ITFLOW_APPROVER_USER_ID=
ITFLOW_STATUS_MAP=
MCP_IDENTITIES_FILE=/var/lib/miautrix-itflow-mcp/identities.toml
MCP_STDIO_IDENTITY=
MCP_ALLOWED_CLIENT_IDS=0
MCP_ALLOWED_PROJECT_IDS=
MCP_READ_ONLY=true
MCP_DB_PATH=/var/lib/miautrix-itflow-mcp/operations.sqlite3
MCP_TRANSPORT=http
MCP_BIND=127.0.0.1
MCP_PORT=8765
MCP_ALLOWED_HOSTS=127.0.0.1:*,localhost:*,[::1]:*
MCP_ALLOWED_ORIGINS=
MCP_ALLOWED_SOURCES=
MCP_TLS_CERT_FILE=
MCP_TLS_KEY_FILE=
WEB_CONFIG_FILE=/var/www/itflow/config.php
WEB_UPLOADS_DIR=/var/www/itflow/uploads
MARIADB_SOCKET_DIR=/run/mysqld
ENV
cat > "$OUT/deploy/unit.service" <<'UNIT'
[Unit]
Description=Miautrix ITFlow MCP
After=network.target
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
User=miautrix-itflow-mcp
Group=miautrix-itflow-mcp
EnvironmentFile=-/etc/miautrix-itflow-mcp/server.env
EnvironmentFile=-/etc/miautrix-itflow-mcp/network.env
ExecStartPre=/usr/local/lib/miautrix-itflow-mcp/check-isolation.py
ExecStartPre=+/usr/bin/python3 -I /opt/miautrix-itflow-mcp/current/mcp_deploy.py boot-guard
ExecStart=/opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp run
Restart=on-failure
RestartSec=5
TimeoutStopSec=45
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/miautrix-itflow-mcp
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
CapabilityBoundingSet=
AmbientCapabilities=
InaccessiblePaths=@WEB_CONFIG_FILE@ @WEB_UPLOADS_DIR@ @MARIADB_SOCKET_DIR@

[Install]
WantedBy=multi-user.target
UNIT
printf 'python=3.13\narchitecture=%s\n' "$ARCH" > "$OUT/deploy/TARGET"
(cd "$OUT/deploy" && { sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example; sha256sum -- wheelhouse/*.whl; } > SHA256SUMS)
echo "Release bundle assembled at $OUT; verify SHA256SUMS and transfer the entire directory."
