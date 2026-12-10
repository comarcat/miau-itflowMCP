#!/usr/bin/env bash
set -euo pipefail
DRY_RUN=0; TARGET=''
while (($#)); do case "$1" in --dry-run) DRY_RUN=1; shift;; -h|--help) echo 'Usage: rollback.sh RELEASE [--dry-run]'; exit 0;; -*) echo "Unknown argument: $1" >&2; exit 2;; *) [[ -z "$TARGET" ]] || { echo 'Too many release names.' >&2; exit 2; }; TARGET=$1; shift;; esac; done
(( EUID == 0 )) || { echo 'Run as root.' >&2; exit 1; }
BASE=/opt/miautrix-itflow-mcp; DATA=/var/lib/miautrix-itflow-mcp; UNIT=miautrix-itflow-mcp.service
[[ "$TARGET" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo 'A valid release name is required.' >&2; exit 2; }
TARGET_PATH=$(realpath -e "$BASE/releases/$TARGET" 2>/dev/null || true)
case "$TARGET_PATH" in "$BASE"/releases/*) ;; *) echo 'Release is missing or resolves outside releases directory.' >&2; exit 1;; esac
[[ -x "$TARGET_PATH/venv/bin/miautrix-itflow-mcp" ]] || { echo 'Release executable is missing.' >&2; exit 1; }
CURRENT=$(realpath -e "$BASE/current"); case "$CURRENT" in "$BASE"/releases/*) ;; *) echo 'Current release resolves outside releases directory.' >&2; exit 1;; esac
META="$DATA/previous-$(basename "$CURRENT")"; [[ -f "$META" ]] || { echo 'No upgrade metadata exists for current release.' >&2; exit 1; }
mapfile -t lines < "$META"; ((${#lines[@]} == 3)) || { echo 'Invalid upgrade metadata.' >&2; exit 1; }
RECORDED_PREVIOUS=$(realpath -e "${lines[0]}" 2>/dev/null || true)
BACKUP=${lines[2]}; PREVIOUS_SCHEMA=${lines[1]}
[[ "$RECORDED_PREVIOUS" == "$TARGET_PATH" ]] || { echo 'Requested target is not the recorded previous release.' >&2; exit 1; }
[[ "$PREVIOUS_SCHEMA" =~ ^[0-9]+$ && -f "$BACKUP" ]] || { echo 'Previous schema or backup is unavailable.' >&2; exit 1; }
for tool in realpath runuser sqlite3 curl systemctl; do command -v "$tool" >/dev/null 2>&1 || { echo "Missing required command: $tool" >&2; exit 1; }; done
[[ "$(runuser -u miautrix-itflow-mcp -- sqlite3 "$BACKUP" 'PRAGMA integrity_check;')" == ok ]] || { echo 'Recorded database backup failed integrity check.' >&2; exit 1; }
BACKUP_SCHEMA=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$BACKUP" 'PRAGMA user_version;')
[[ "$BACKUP_SCHEMA" == "$PREVIOUS_SCHEMA" ]] || { echo 'Backup schema does not match the recorded previous release schema.' >&2; exit 1; }
CURRENT_SCHEMA=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" 'PRAGMA user_version;')
[[ "$CURRENT_SCHEMA" =~ ^[0-9]+$ ]] || { echo 'Could not read current schema version.' >&2; exit 1; }
BIND=$(sed -n 's/^MCP_BIND=//p' /etc/miautrix-itflow-mcp/lan.env 2>/dev/null | tail -n 1)
BIND=${BIND:-$(sed -n 's/^MCP_BIND=//p' /etc/miautrix-itflow-mcp/lan.env 2>/dev/null | tail -n 1)}
BIND=${BIND:-$(sed -n 's/^MCP_BIND=//p' /etc/miautrix-itflow-mcp/server.env | tail -n 1)}; BIND=${BIND:-127.0.0.1}
PORT=$(sed -n 's/^MCP_PORT=//p' /etc/miautrix-itflow-mcp/server.env | tail -n 1); PORT=${PORT:-8765}
if [[ "$BIND" == *:* ]]; then HOST="[$BIND]"; else HOST=$BIND; fi
if [[ -f /etc/miautrix-itflow-mcp/lan.env ]]; then HEALTH_URL="https://$HOST:$PORT/healthz"; CURL_CA=(--cacert /etc/miautrix-itflow-mcp/client-ca.pem); else HEALTH_URL="http://$HOST:$PORT/healthz"; CURL_CA=(); fi
health_check() {
  for _ in {1..30}; do
    if ! systemctl is-active --quiet "$UNIT"; then break; fi
    if curl --fail --silent --max-time 2 "${CURL_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1; then
      sleep 3
      if systemctl is-active --quiet "$UNIT" && curl --fail --silent --max-time 2 "${CURL_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1; then return 0; fi
    fi
    sleep 1
  done
  return 1
}
if (( DRY_RUN )); then
  echo 'DRY RUN: no service, release or database changes were made.'
  printf 'Would roll back to %s. Current schema=%s; previous schema=%s.\n' "$TARGET" "$CURRENT_SCHEMA" "$PREVIOUS_SCHEMA"
  if (( CURRENT_SCHEMA > PREVIOUS_SCHEMA )); then echo "Would preserve current database at $DATA/state.sqlite3.before-rollback-$TARGET, then restore $BACKUP; audit operations added since backup would be lost from the restored audit."; fi
  exit 0
fi
systemctl stop "$UNIT"
if (( CURRENT_SCHEMA > PREVIOUS_SCHEMA )); then
  KEEP="$DATA/state.sqlite3.before-rollback-$TARGET"
  [[ ! -e "$KEEP" ]] || { echo 'Preservation file already exists; move it safely before retrying.' >&2; systemctl start "$UNIT" || true; health_check || echo 'Current service did not pass health/stability check.' >&2; exit 1; }
  runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" ".backup '$KEEP'"
  chown miautrix-itflow-mcp:miautrix-itflow-mcp "$KEEP"; chmod 0600 "$KEEP"
  if [[ "$(runuser -u miautrix-itflow-mcp -- sqlite3 "$KEEP" 'PRAGMA integrity_check;')" != ok ]]; then echo 'Current database copy failed integrity check.' >&2; systemctl start "$UNIT" || true; health_check || echo 'Current service did not pass health/stability check.' >&2; exit 1; fi
  echo "Restoring prior schema. MCP audit operations written after backup time will be absent from the restored database; preserved current copy: $KEEP" >&2
  runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" ".restore '$BACKUP'"
fi
ln -s "$TARGET_PATH" "$BASE/current.next"; mv -Tf "$BASE/current.next" "$BASE/current"
systemctl reset-failed "$UNIT" || true; systemctl start "$UNIT"
health_check || { echo 'Rollback release did not pass health/stability check.' >&2; exit 1; }
echo "Rolled back to $TARGET."
