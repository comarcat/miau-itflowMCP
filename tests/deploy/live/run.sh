#!/usr/bin/env bash
set -euo pipefail

[[ "$(hostname)" == "miau-itflow-test" ]] || {
  echo "Refusing: live deployment tests only run in miau-itflow-test." >&2
  exit 2
}
[[ "$(id -u)" == "0" ]] || {
  echo "Run this script as root inside miau-itflow-test only." >&2
  exit 2
}
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
BUNDLE="${1:-}"
[[ -n "$BUNDLE" && -d "$BUNDLE" ]] || {
  echo "Usage: tests/deploy/live/run.sh BUNDLE_DEPLOY_DIRECTORY" >&2
  exit 2
}
python3 -I "$ROOT/deploy/mcp_deploy.py" preflight
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT
cp -- "$BUNDLE/unit.service" "$TMP/miautrix-itflow-mcp.service"
systemd-analyze verify "$TMP/miautrix-itflow-mcp.service"
echo "Real systemd sandbox preflight and unit syntax passed."
echo "Full lifecycle scenarios are not implemented by this smoke harness."
