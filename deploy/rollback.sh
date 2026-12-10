#!/usr/bin/env bash
set -euo pipefail
DRY_RUN=0
for arg in "$@"; do [[ "$arg" == --dry-run ]] && DRY_RUN=1; done
BASE=/opt/miautrix-itflow-mcp
TARGET="${1:-}"
run() { if (( DRY_RUN )); then printf 'DRY RUN: %s\n' "$1"; else eval "$1"; fi; }
(( EUID == 0 )) || { echo 'Run as root.' >&2; exit 1; }
[[ -n "$TARGET" && -d "$BASE/releases/$TARGET" ]] || { echo 'Usage: rollback.sh RELEASE_ID [--dry-run]' >&2; exit 2; }
run 'systemctl stop miautrix-itflow-mcp.service'
run "ln -sfn '$BASE/releases/$TARGET' '$BASE/current'"
run 'systemctl start miautrix-itflow-mcp.service'
echo 'SQLite is not automatically rolled back; restore a consistent backup only if schema compatibility requires it.'
