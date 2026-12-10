#!/usr/bin/env bash
set -euo pipefail
DRY_RUN=0
for arg in "$@"; do [[ "$arg" == --dry-run ]] && DRY_RUN=1; done
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RELEASE="${RELEASE:-$(date -u +%Y%m%d%H%M%S)}"
BASE=/opt/miautrix-itflow-mcp
CONFIG=/etc/miautrix-itflow-mcp
DATA=/var/lib/miautrix-itflow-mcp
run() { if (( DRY_RUN )); then printf 'DRY RUN: %s\n' "$1"; else eval "$1"; fi; }
if (( EUID != 0 )); then echo 'Run as root.' >&2; exit 1; fi
if ! getent passwd miautrix-itflow-mcp >/dev/null; then run 'useradd --system --home /var/lib/miautrix-itflow-mcp --no-create-home --shell /usr/sbin/nologin miautrix-itflow-mcp'; fi
run "install -d -o root -g root -m 0755 '$BASE/releases/$RELEASE' '$CONFIG'"
run "install -d -o miautrix-itflow-mcp -g miautrix-itflow-mcp -m 0750 '$DATA'"
if [[ ! -e "$CONFIG/server.env" ]]; then
  run "install -o root -g miautrix-itflow-mcp -m 0640 '$ROOT/deploy/server.env.example' '$CONFIG/server.env'"
else echo 'Existing configuration preserved.'; fi
if [[ ! -e "$CONFIG/itflow-api-key" ]]; then run "install -o root -g miautrix-itflow-mcp -m 0640 /dev/null '$CONFIG/itflow-api-key'"; else echo 'Existing API key preserved.'; fi
run "python3 -m venv '$BASE/releases/$RELEASE/venv'"
run "'$BASE/releases/$RELEASE/venv/bin/pip' install '$ROOT'"
run "ln -sfn '$BASE/releases/$RELEASE' '$BASE/current'"
run "install -o root -g root -m 0644 '$ROOT/deploy/miautrix-itflow-mcp.service' /etc/systemd/system/miautrix-itflow-mcp.service"
run 'systemctl daemon-reload'
echo 'Installed in read-only mode. Configure env and key, then start explicitly; writes remain disabled.'
