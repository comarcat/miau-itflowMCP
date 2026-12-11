#!/usr/bin/env bash
set -Eeuo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
DRY=0; PREFIX=
while (($#)); do case $1 in --dry-run) DRY=1; shift;; --root-prefix) (($#>=2))||exit 2; PREFIX=$2; shift 2;; -h|--help) echo 'upgrade.sh [--dry-run]'; exit 0;; *) echo "Unknown argument: $1" >&2; exit 2;; esac; done
if [[ -n $PREFIX ]]; then [[ ${MIAUTRIX_TEST_MODE:-} == 1 && $EUID != 0 && $PREFIX != / && -d $PREFIX ]] || { echo 'Unsafe test root prefix.' >&2; exit 2; }; ROOT=$PREFIX
else ROOT=; (( DRY )) || (( EUID==0 )) || { echo 'Run as root, or use --dry-run.' >&2; exit 1; }; fi
p(){ printf '%s%s' "$ROOT" "$1"; }
BASE=$(p /opt/miautrix-itflow-mcp); ETC=$(p /etc/miautrix-itflow-mcp); DATA=$(p /var/lib/miautrix-itflow-mcp); META_DIR=$(p /var/lib/miautrix-itflow-mcp-deploy); UNIT_FILE=$(p /etc/systemd/system/miautrix-itflow-mcp.service); DROPIN=$(p /etc/systemd/system/miautrix-itflow-mcp.service.d/10-miautrix-deploy.conf); UNIT=miautrix-itflow-mcp.service
[[ -f $HERE/SHA256SUMS && -f $HERE/requirements.txt && -f $HERE/TARGET ]] || { echo 'Release bundle is incomplete.' >&2; exit 1; }
(cd "$HERE" && sha256sum --check SHA256SUMS >/dev/null)
command -v python3 >/dev/null && python3 -c 'import sys; assert sys.version_info >= (3,12); import ensurepip' || { echo 'Install: apt-get update && apt-get install -y python3 python3-venv sqlite3 curl' >&2; exit 1; }
for c in sqlite3 curl systemctl systemd-analyze runuser; do command -v "$c" >/dev/null || { echo "Missing $c. Install: apt-get update && apt-get install -y python3 python3-venv sqlite3 curl" >&2; exit 1; }; done
source "$HERE/lib.sh"
current=$(realpath -e "$BASE/current") || { echo 'No current release.' >&2; exit 1; }
[[ $current == "$BASE"/releases/* ]] || { echo 'Current release escapes releases directory.' >&2; exit 1; }
RELEASE=${RELEASE:-$(date -u +%Y%m%d%H%M%S)}; valid_release_name "$RELEASE" || { echo 'Unsafe release name.' >&2; exit 2; }
R="$BASE/releases/$RELEASE"; [[ ! -e $R ]] || { echo 'Release name already exists.' >&2; exit 1; }
shopt -s nullglob; wheels=("$HERE"/*.whl); shopt -u nullglob; ((${#wheels[@]}==1)) || { echo 'Bundle must contain one wheel.' >&2; exit 1; }
if [[ -n $PREFIX || $DRY == 1 ]]; then echo 'DRY RUN: no files, service state or database were changed.'; printf 'Would snapshot database, install %s, verify unit and health, and restore %s on failure.\n' "$RELEASE" "$(basename "$current")"; exit 0; fi
load_unit_settings
systemd-analyze verify "$UNIT_FILE"
transaction_begin
if (( TX_WAS_ACTIVE )); then systemctl stop "$UNIT"; fi
install -d -o root -g root -m 0700 "$META_DIR/backups" "$META_DIR/releases"
old_schema=$(runuser -u miautrix-itflow-mcp -- sqlite3 "$(p /var/lib/miautrix-itflow-mcp/state.sqlite3)" 'PRAGMA user_version;')
[[ $old_schema =~ ^[0-9]+$ ]] || { echo 'Cannot read database schema version.' >&2; exit 1; }
backup="$META_DIR/backups/$RELEASE.sqlite3"; rm -f -- "$backup"
runuser -u miautrix-itflow-mcp -- sqlite3 "$(p /var/lib/miautrix-itflow-mcp/state.sqlite3)" ".backup '$backup'"
[[ $(runuser -u miautrix-itflow-mcp -- sqlite3 "$backup" 'PRAGMA integrity_check;') == ok ]] || { echo 'Database backup integrity check failed.' >&2; exit 1; }
install -d -o root -g root -m 0755 "$R"; python3 -m venv "$R/venv"
"$R/venv/bin/pip" install --no-index --find-links "$HERE/wheelhouse" --require-hashes -r "$HERE/requirements.txt"
"$R/venv/bin/pip" install --no-index --no-deps "${wheels[0]}"
cp "$HERE/miautrix-itflow-mcp.service" "$UNIT_FILE"
sed -i "s|@RELEASE_EXECUTABLE@|$R/venv/bin/miautrix-itflow-mcp serve|g" "$UNIT_FILE"
systemd-analyze verify "$UNIT_FILE"
ln -s "$R" "$BASE/current.next"; mv -Tf "$BASE/current.next" "$BASE/current"
printf '%s\n%s\n%s\n' "$current" "$old_schema" "$backup" > "$META_DIR/releases/$RELEASE.meta"
systemctl daemon-reload
if (( TX_WAS_ACTIVE )); then systemctl reset-failed "$UNIT"; systemctl start "$UNIT"; health_check; fi
transaction_commit
echo "Upgraded to $RELEASE; previous=$current; backup=$backup"
