#!/usr/bin/env bash
set -euo pipefail
DRY_RUN=0
while (($#)); do case "$1" in --dry-run) DRY_RUN=1; shift;; -h|--help) echo 'Usage: upgrade.sh [--dry-run]'; exit 0;; *) echo "Unknown argument: $1" >&2; exit 2;; esac; done
(( EUID == 0 )) || { echo 'Run as root.' >&2; exit 1; }
BASE=/opt/miautrix-itflow-mcp; DATA=/var/lib/miautrix-itflow-mcp; UNIT=miautrix-itflow-mcp.service
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; RELEASE="${RELEASE:-$(date -u +%Y%m%d%H%M%S)}"
[[ "$RELEASE" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo 'Invalid release name.' >&2; exit 2; }
realpath -e "$ROOT" >/dev/null
for tool in python3 sqlite3 curl; do command -v "$tool" >/dev/null 2>&1 || { echo "Missing $tool; install with apt-get update && apt-get install -y python3 python3-venv sqlite3 curl" >&2; exit 1; }; done
python3 -c 'import ensurepip' >/dev/null 2>&1 || { echo 'Missing python3-venv; install with apt-get update && apt-get install -y python3 python3-venv sqlite3 curl' >&2; exit 1; }
python3 -c 'import sys; raise SystemExit(sys.version_info < (3,12))' || { echo 'Python 3.12 or later is required.' >&2; exit 1; }
shopt -s nullglob; wheels=("$ROOT"/deploy/*.whl); shopt -u nullglob
((${#wheels[@]} == 1)) && [[ -f "$ROOT/deploy/requirements.txt" && -f "$ROOT/deploy/SHA256SUMS" ]] || { echo 'Invalid release bundle.' >&2; exit 1; }
(cd "$ROOT/deploy" && sha256sum --check SHA256SUMS >/dev/null) || { echo 'Release checksum verification failed.' >&2; exit 1; }
[[ -f "$ROOT/deploy/TARGET" && -d "$ROOT/deploy/wheelhouse" ]] || { echo 'Bundle target manifest or wheelhouse is missing.' >&2; exit 1; }
TARGET_PYTHON=$(sed -n 's/^python=//p' "$ROOT/deploy/TARGET"); TARGET_ARCH=$(sed -n 's/^architecture=//p' "$ROOT/deploy/TARGET")
[[ "$TARGET_PYTHON" == 3.13 && ( "$TARGET_ARCH" == x86_64 || "$TARGET_ARCH" == aarch64 ) ]] || { echo 'Unsupported or malformed bundle target.' >&2; exit 1; }
[[ "$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" == "$TARGET_PYTHON" ]] || { echo "Bundle requires Python $TARGET_PYTHON; no changes were made." >&2; exit 1; }
[[ "$(uname -m)" == "$TARGET_ARCH" ]] || { echo "Bundle requires architecture $TARGET_ARCH; no changes were made." >&2; exit 1; }
[[ -L "$BASE/current" ]] || { echo 'No current release; use install.sh first.' >&2; exit 1; }
PREVIOUS=$(realpath -e "$BASE/current"); case "$PREVIOUS" in "$BASE"/releases/*) ;; *) echo 'Current release resolves outside releases directory.' >&2; exit 1;; esac
TARGET="$BASE/releases/$RELEASE"; [[ ! -e "$TARGET" ]] || { echo 'Release already exists.' >&2; exit 1; }
OLD_SCHEMA=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" 'PRAGMA user_version;' 2>/dev/null || true)
[[ "$OLD_SCHEMA" =~ ^[0-9]+$ ]] || { echo 'Could not read SQLite schema version.' >&2; exit 1; }
BACKUP="$DATA/backups/$RELEASE.sqlite3"
[[ ! -e "$BACKUP" ]] || { echo 'A backup already exists for this release name.' >&2; exit 1; }
BIND=$(sed -n 's/^MCP_BIND=//p' /etc/miautrix-itflow-mcp/lan.env 2>/dev/null | tail -n 1)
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
  echo 'DRY RUN: no changes were made; no database backup or release directory was created.'
  printf 'Would stop service, back up schema %s to %s, install %s and health-check before commit.\n' "$OLD_SCHEMA" "$BACKUP" "$RELEASE"
  exit 0
fi
systemctl stop "$UNIT"
install -d -o miautrix-itflow-mcp -g miautrix-itflow-mcp -m 0700 "$(dirname "$BACKUP")"
runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" ".backup '$BACKUP'"
chown miautrix-itflow-mcp:miautrix-itflow-mcp "$BACKUP"; chmod 0600 "$BACKUP"
if [[ "$(runuser -u miautrix-itflow-mcp -- sqlite3 "$BACKUP" 'PRAGMA integrity_check;')" != ok ]]; then
  echo 'Database backup integrity check failed.' >&2
  systemctl start "$UNIT"
  health_check || echo 'Previous service did not pass health/stability check.' >&2
  exit 1
fi
BACKUP_SCHEMA=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$BACKUP" 'PRAGMA user_version;')
[[ "$BACKUP_SCHEMA" =~ ^[0-9]+$ ]] || { echo 'Could not read schema version from consistent backup.' >&2; systemctl start "$UNIT"; health_check || echo 'Previous service did not pass health/stability check.' >&2; exit 1; }
OLD_SCHEMA=$BACKUP_SCHEMA
install -d -o root -g root -m 0755 "$TARGET"; python3 -m venv "$TARGET/venv"
"$TARGET/venv/bin/pip" install --no-index --find-links "$ROOT/deploy/wheelhouse" --require-hashes -r "$ROOT/deploy/requirements.txt"
"$TARGET/venv/bin/pip" install --no-index --no-deps "${wheels[0]}"
install -o root -g root -m 0644 "$ROOT/deploy/miautrix-itflow-mcp.service" "/etc/systemd/system/$UNIT"
systemctl daemon-reload
ln -s "$TARGET" "$BASE/current.next"; mv -Tf "$BASE/current.next" "$BASE/current"
systemctl reset-failed "$UNIT" || true
systemctl start "$UNIT"
BIND=$(sed -n 's/^Environment=MCP_BIND=//p' "/etc/systemd/system/$UNIT.d/20-itflow-isolation.conf" 2>/dev/null | tail -n 1)
BIND=${BIND:-$(sed -n 's/^MCP_BIND=//p' /etc/miautrix-itflow-mcp/server.env | tail -n 1)}; BIND=${BIND:-127.0.0.1}
PORT=$(sed -n 's/^MCP_PORT=//p' /etc/miautrix-itflow-mcp/server.env | tail -n 1); PORT=${PORT:-8765}
if [[ "$BIND" == *:* ]]; then HOST="[$BIND]"; else HOST=$BIND; fi
if grep -q 'Environment=MCP_TLS_CERT_FILE=' "/etc/systemd/system/$UNIT.d/20-itflow-isolation.conf" 2>/dev/null; then HEALTH_URL="https://$HOST:$PORT/healthz"; CURL_CA=(--cacert /etc/miautrix-itflow-mcp/client-ca.pem); else HEALTH_URL="http://$HOST:$PORT/healthz"; CURL_CA=(); fi
ok=0
for _ in {1..30}; do
  if ! systemctl is-active --quiet "$UNIT"; then break; fi
  if curl --fail --silent --show-error --max-time 2 "${CURL_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1 && systemctl is-active --quiet "$UNIT"; then sleep 3; if systemctl is-active --quiet "$UNIT" && curl --fail --silent --max-time 2 "${CURL_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1; then ok=1; break; fi; fi
  sleep 1
done
if (( ! ok )); then
  echo 'New release failed health/stability check; restoring previous release and database.' >&2
  systemctl stop "$UNIT" || true
  ln -s "$PREVIOUS" "$BASE/current.next"; mv -Tf "$BASE/current.next" "$BASE/current"
  NEW_SCHEMA=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" 'PRAGMA user_version;' 2>/dev/null || true)
  [[ "$NEW_SCHEMA" =~ ^[0-9]+$ ]] || { echo 'Could not determine post-upgrade schema; service remains stopped for operator review.' >&2; exit 1; }
  restore_database=0
  if [[ "$NEW_SCHEMA" =~ ^[0-9]+$ ]] && (( NEW_SCHEMA > OLD_SCHEMA )); then
    FAILED_COPY="$DATA/state.sqlite3.failed-$RELEASE"
    runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" ".backup '$FAILED_COPY'"
    chown miautrix-itflow-mcp:miautrix-itflow-mcp "$FAILED_COPY"; chmod 0600 "$FAILED_COPY"
    [[ "$(runuser -u miautrix-itflow-mcp -- sqlite3 "$FAILED_COPY" 'PRAGMA integrity_check;')" == ok ]] || { echo 'Could not preserve current database; automatic restore stopped for operator review.' >&2; exit 1; }
    echo "Preserved post-migration database at $FAILED_COPY. Operations recorded since the matching backup may be absent after restore." >&2
    restore_database=1
  fi
  if (( restore_database )); then runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" ".restore '$BACKUP'"; fi
  systemctl start "$UNIT" || true
  health_check || echo 'Restored previous release did not pass health/stability check.' >&2
  exit 1
fi
runuser -u miautrix-itflow-mcp -- sqlite3 "$DATA/state.sqlite3" 'PRAGMA user_version;' > "$DATA/schema-$RELEASE"
printf '%s\n%s\n%s\n' "$PREVIOUS" "$OLD_SCHEMA" "$BACKUP" > "$DATA/previous-$RELEASE"
chown miautrix-itflow-mcp:miautrix-itflow-mcp "$DATA/schema-$RELEASE" "$DATA/previous-$RELEASE"; chmod 0600 "$DATA/schema-$RELEASE" "$DATA/previous-$RELEASE"
mapfile -t releases < <(find "$BASE/releases" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort -r)
for old in "${releases[@]:3}"; do [[ "$BASE/releases/$old" == "$PREVIOUS" ]] || rm -rf -- "$BASE/releases/$old"; done
mapfile -t backups < <(find "$DATA/backups" -maxdepth 1 -type f -name '*.sqlite3' -printf '%f\n' | sort -r)
for old in "${backups[@]:3}"; do rm -f -- "$DATA/backups/$old"; done
echo "Upgrade $RELEASE healthy; previous release and consistent database backup recorded."
