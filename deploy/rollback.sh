#!/usr/bin/env bash
set -Eeuo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
DRY=0; PREFIX=; TARGET=
while (($#)); do case $1 in --dry-run) DRY=1; shift;; --root-prefix) (($#>=2))||exit 2; PREFIX=$2; shift 2;; -h|--help) echo 'rollback.sh RELEASE [--dry-run]'; exit 0;; -*) echo "Unknown argument: $1" >&2; exit 2;; *) [[ -z $TARGET ]] || { echo 'Too many release names.' >&2; exit 2; }; TARGET=$1; shift;; esac; done
if [[ -n $PREFIX ]]; then [[ ${MIAUTRIX_TEST_MODE:-} == 1 && $EUID != 0 && $PREFIX != / && -d $PREFIX ]] || { echo 'Unsafe test root prefix.' >&2; exit 2; }; ROOT=$PREFIX
else ROOT=; (( DRY )) || (( EUID==0 )) || { echo 'Run as root, or use --dry-run.' >&2; exit 1; }; fi
p(){ printf '%s%s' "$ROOT" "$1"; }
BASE=$(p /opt/miautrix-itflow-mcp); ETC=$(p /etc/miautrix-itflow-mcp); DATA=$(p /var/lib/miautrix-itflow-mcp); META_DIR=$(p /var/lib/miautrix-itflow-mcp-deploy); UNIT_FILE=$(p /etc/systemd/system/miautrix-itflow-mcp.service); DROPIN=$(p /etc/systemd/system/miautrix-itflow-mcp.service.d/10-miautrix-deploy.conf); UNIT=miautrix-itflow-mcp.service
source "$HERE/lib.sh"
TARGET_PATH=$(resolve_release "$TARGET") || { echo 'Release missing or outside releases directory.' >&2; exit 1; }
CURRENT=$(realpath -e "$BASE/current") || exit 1; [[ $CURRENT == "$BASE"/releases/* ]] || exit 1
META="$META_DIR/releases/$(basename "$CURRENT").meta"; [[ -f $META ]] || { echo 'No rollback metadata for current release.' >&2; exit 1; }
mapfile -t row < "$META"; ((${#row[@]}==3)) || { echo 'Invalid rollback metadata.' >&2; exit 1; }
[[ $(realpath -e "${row[0]}") == "$TARGET_PATH" ]] || { echo 'Target does not match recorded previous release.' >&2; exit 1; }
OLD_SCHEMA=${row[1]}; BACKUP=${row[2]}; [[ $OLD_SCHEMA =~ ^[0-9]+$ && -f $BACKUP ]] || { echo 'Rollback database metadata is unavailable.' >&2; exit 1; }
if [[ -n $PREFIX || $DRY == 1 ]]; then echo 'DRY RUN: no release, service state or database changes were made.'; printf 'Would restore %s; when schema is newer than %s, preserve current DB then restore %s (newer audit operations would be absent).\n' "$TARGET_PATH" "$OLD_SCHEMA" "$BACKUP"; exit 0; fi
load_unit_settings
[[ $(runuser -u miautrix-itflow-mcp -- sqlite3 "$BACKUP" 'PRAGMA integrity_check;') == ok ]] || { echo 'Backup integrity check failed.' >&2; exit 1; }
current_schema=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$(p /var/lib/miautrix-itflow-mcp/state.sqlite3)" 'PRAGMA user_version;')
[[ $current_schema =~ ^[0-9]+$ ]] || { echo 'Cannot read database schema.' >&2; exit 1; }
transaction_begin
if (( TX_WAS_ACTIVE )); then systemctl stop "$UNIT"; fi
if (( current_schema > OLD_SCHEMA )); then
  echo "Restoring this backup removes MCP audit operations recorded since it; preserve $DATA/state.sqlite3 first." >&2
  runuser -u miautrix-itflow-mcp -- sqlite3 "$(p /var/lib/miautrix-itflow-mcp/state.sqlite3)" ".backup '$DATA/state.sqlite3.before-rollback-$(basename "$CURRENT")'"
  runuser -u miautrix-itflow-mcp -- sqlite3 "$(p /var/lib/miautrix-itflow-mcp/state.sqlite3)" ".restore '$BACKUP'"
fi
activate_release "$TARGET_PATH"
if (( TX_WAS_ACTIVE )); then systemctl start "$UNIT"; health_check; fi
transaction_commit
echo "Rolled back to $TARGET_PATH."
