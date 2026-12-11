#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UV=uv
if ! command -v "$UV" >/dev/null 2>&1; then
  TOOLS="$ROOT/dist/wsl-proof-tools"
  python3 -m venv "$TOOLS"
  "$TOOLS/bin/python" -m pip install --disable-pip-version-check uv
  PATH="$TOOLS/bin:$PATH"
  export PATH
fi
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
cat > "$WORK/prove_database_helper.py" <<'PY'
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

helper = Path(sys.argv[1])
with tempfile.TemporaryDirectory(prefix="mcp-db-helper-proof-") as temporary:
    state = Path(temporary) / "state"
    state.mkdir(mode=0o700)
    database = state / "state.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE audit (value TEXT)")
    connection.execute("INSERT INTO audit VALUES ('before')")
    connection.execute("PRAGMA user_version=4")
    connection.commit()

    def run(operation: str, *arguments: str) -> str:
        result = subprocess.run(
            ["python3", "-I", str(helper), operation, "--state-dir", str(state), *arguments],
            check=True,
            text=True,
            capture_output=True,
        )
        return result.stdout

    run("init")
    backup = json.loads(
        run("backup", "--database", str(database), "--name", "wal-proof.sqlite3")
    )
    connection.execute("INSERT INTO audit VALUES ('after')")
    connection.commit()
    run(
        "restore",
        "--database",
        str(database),
        "--name",
        backup["name"],
        "--sha256",
        backup["sha256"],
    )
    values = sqlite3.connect(database).execute("SELECT value FROM audit ORDER BY rowid").fetchall()
    assert values == [("before",)]
    assert backup["schema"] == 4 and len(backup["sha256"]) == 64
    linked = state / "linked.sqlite3"
    linked.symlink_to(database)
    refused = subprocess.run(
        ["python3", "-I", str(helper), "schema", "--state-dir", str(state), "--database", str(linked)],
        text=True,
        capture_output=True,
    )
    assert refused.returncode != 0
print("Database helper WAL backup/restore, schema, checksum and symlink refusal passed.")
PY
python3 -I "$WORK/prove_database_helper.py" "$BUNDLE/deploy/database_helper.py"
echo "Offline bundle proof passed (help, new-token, valid check, invalid check)."
