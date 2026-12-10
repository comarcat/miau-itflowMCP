#!/usr/bin/env bash
set -euo pipefail
DRY_RUN=0
for arg in "$@"; do [[ "$arg" == --dry-run ]] && DRY_RUN=1; done
BASE=/opt/miautrix-itflow-mcp
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RELEASE="${RELEASE:-$(date -u +%Y%m%d%H%M%S)}"
run() { if (( DRY_RUN )); then printf 'DRY RUN: %s\n' "$1"; else eval "$1"; fi; }
(( EUID == 0 )) || { echo 'Run as root.' >&2; exit 1; }
run "install -d -o root -g root -m 0755 '$BASE/releases/$RELEASE'"
run "python3 -m venv '$BASE/releases/$RELEASE/venv'"
run "'$BASE/releases/$RELEASE/venv/bin/pip' install '$ROOT'"
if [[ -e /var/lib/miautrix-itflow-mcp/state.sqlite3 ]]; then
  run "sqlite3 /var/lib/miautrix-itflow-mcp/state.sqlite3 '.backup /var/lib/miautrix-itflow-mcp/state.sqlite3.pre-upgrade-$RELEASE'"
fi
run "systemctl stop miautrix-itflow-mcp.service"
PREVIOUS="$(readlink -f "$BASE/current" || true)"
run "ln -sfn '$BASE/releases/$RELEASE' '$BASE/current'"
if (( ! DRY_RUN )); then systemctl start miautrix-itflow-mcp.service || { ln -sfn "$PREVIOUS" "$BASE/current"; systemctl start miautrix-itflow-mcp.service; exit 1; }; fi
