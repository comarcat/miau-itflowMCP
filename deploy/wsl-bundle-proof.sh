#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UV=uv
command -v "$UV" >/dev/null 2>&1 || UV=uv.exe
command -v "$UV" >/dev/null 2>&1 || {
  echo "uv (or uv.exe on the Windows PATH) must be available." >&2
  exit 1
}
WORK="$(mktemp -d "$ROOT/dist/wsl-proof.XXXXXX")"
CONFIG_WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK" "$CONFIG_WORK"' EXIT
BUNDLE="$WORK/bundle"
mkdir "$BUNDLE"
UV="$UV" bash "$ROOT/deploy/assemble-release.sh" --output "$BUNDLE" --arch x86_64

cd "$BUNDLE/deploy"
sha256sum --check SHA256SUMS
python3 -m venv "$WORK/venv"
PY="$WORK/venv/bin/python"
"$PY" -m pip install --no-index --find-links wheelhouse --require-hashes -r requirements.txt
"$PY" -m pip install --no-index --no-deps ./*.whl
CLI="$WORK/venv/bin/miautrix-itflow-mcp"
"$CLI" --help
TOKEN_OUTPUT="$("$CLI" new-token)"
printf '%s\n' "$TOKEN_OUTPUT" | "$PY" -c '
import hashlib
import re
import sys
lines = sys.stdin.read().splitlines()
if len(lines) != 2 or not re.fullmatch(r"token=[0-9a-f]{64}", lines[0]) or not re.fullmatch(r"sha256=[0-9a-f]{64}", lines[1]):
    raise SystemExit("new-token output format is invalid")
if hashlib.sha256(lines[0].split("=", 1)[1].encode()).hexdigest() != lines[1].split("=", 1)[1]:
    raise SystemExit("new-token hash does not match")
'

mkdir "$CONFIG_WORK/config"
printf 'fake-api-key-for-bundle-proof\n' > "$CONFIG_WORK/config/api-key"
chmod 0600 "$CONFIG_WORK/config/api-key"
cat > "$CONFIG_WORK/config/identities.toml" <<'TOML'
[[identity]]
name = "proof-reader"
role = "reader"
token_sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
client_ids = [0]
TOML
export ITFLOW_BASE_URL="https://itflow.example.invalid"
export ITFLOW_API_KEY_FILE="$CONFIG_WORK/config/api-key"
export MCP_IDENTITIES_FILE="$CONFIG_WORK/config/identities.toml"
export MCP_STDIO_IDENTITY=proof-reader
export MCP_ALLOWED_CLIENT_IDS=0
export MCP_DB_PATH="$CONFIG_WORK/config/state.sqlite3"
export MCP_TRANSPORT=stdio
export MCP_READ_ONLY=true
"$CLI" check
if MCP_TRANSPORT=invalid "$CLI" check; then
  echo "Invalid configuration unexpectedly passed check." >&2
  exit 1
fi
echo "Offline bundle proof passed (help, new-token, valid check, invalid check)."
