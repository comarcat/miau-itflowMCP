#!/usr/bin/env bash
set -Eeuo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
DRY=0; PREFIX=; LAN=; SOURCES=; CERT=; KEY=; CA=; FLOW_ROOT=; FLOW_CONFIG=; FLOW_UPLOADS=; SOCKET_DIR=/run/mysqld
while (($#)); do
  case $1 in
    --dry-run) DRY=1; shift;;
    --root-prefix) (($#>=2)) || exit 2; PREFIX=$2; shift 2;;
    --lan-address) (($#>=2)) || exit 2; LAN=$2; shift 2;;
    --allowed-sources) (($#>=2)) || exit 2; SOURCES=$2; shift 2;;
    --tls-cert) (($#>=2)) || exit 2; CERT=$2; shift 2;;
    --tls-key) (($#>=2)) || exit 2; KEY=$2; shift 2;;
    --client-ca) (($#>=2)) || exit 2; CA=$2; shift 2;;
    --itflow-root) (($#>=2)) || exit 2; FLOW_ROOT=$2; shift 2;;
    --itflow-config) (($#>=2)) || exit 2; FLOW_CONFIG=$2; shift 2;;
    --itflow-uploads) (($#>=2)) || exit 2; FLOW_UPLOADS=$2; shift 2;;
    --mariadb-dir) (($#>=2)) || exit 2; SOCKET_DIR=$2; shift 2;;
    -h|--help) echo 'install.sh [--dry-run] [--lan-address IP --allowed-sources CIDR[,CIDR...]] [--tls-cert FILE --tls-key FILE --client-ca FILE] [--itflow-root DIR --itflow-config FILE --itflow-uploads DIR --mariadb-dir DIR]'; exit 0;;
    *) echo "Unknown argument: $1" >&2; exit 2;;
  esac
done
if [[ -n $PREFIX ]]; then
  [[ ${MIAUTRIX_TEST_MODE:-} == 1 && $EUID != 0 && $PREFIX != / && -d $PREFIX ]] || { echo 'Test root prefix is allowed only in test mode, as non-root, with an existing non-/ directory.' >&2; exit 2; }
  ROOT=$PREFIX
else ROOT=; (( DRY )) || (( EUID == 0 )) || { echo 'Run as root, or use --dry-run.' >&2; exit 1; }
fi
p() { printf '%s%s' "$ROOT" "$1"; }
BASE=$(p /opt/miautrix-itflow-mcp); ETC=$(p /etc/miautrix-itflow-mcp); DATA=$(p /var/lib/miautrix-itflow-mcp)
META_DIR=$(p /var/lib/miautrix-itflow-mcp-deploy); UNIT_FILE=$(p /etc/systemd/system/miautrix-itflow-mcp.service); DROPIN=$(p /etc/systemd/system/miautrix-itflow-mcp.service.d/10-miautrix-deploy.conf)
UNIT=miautrix-itflow-mcp.service; SERVICE_USER=miautrix-itflow-mcp; SERVICE_GROUP=miautrix-itflow-mcp
[[ -n $FLOW_ROOT && -n $FLOW_CONFIG && -n $FLOW_UPLOADS ]] || { echo 'Give the ITFlow root, config.php and uploads paths explicitly.' >&2; exit 2; }
[[ -f $HERE/SHA256SUMS && -f $HERE/requirements.txt && -f $HERE/TARGET ]] || { echo 'Release bundle is incomplete.' >&2; exit 1; }
(cd "$HERE" && sha256sum --check SHA256SUMS >/dev/null) || { echo 'SHA256SUMS verification failed.' >&2; exit 1; }
command -v python3 >/dev/null && python3 -c 'import sys; assert sys.version_info >= (3,12); import ensurepip' || { echo 'Install prerequisites with: apt-get update && apt-get install -y python3 python3-venv sqlite3 curl' >&2; exit 1; }
for c in sqlite3 curl systemctl systemd-analyze runuser; do command -v "$c" >/dev/null || { echo "Missing $c. Install: apt-get update && apt-get install -y python3 python3-venv sqlite3 curl" >&2; exit 1; }; done
[[ -d $FLOW_ROOT && -f $FLOW_CONFIG && -d $FLOW_UPLOADS && -d $SOCKET_DIR ]] || { echo 'Isolation positive control failed: confirm existing ITFlow root/config/uploads and /run/mysqld paths.' >&2; exit 1; }
if [[ -n $LAN || -n $SOURCES || -n $CERT || -n $KEY || -n $CA ]]; then
  [[ -n $LAN && -n $SOURCES && -n $CERT && -n $KEY && -n $CA ]] || { echo 'LAN mode needs address, allowed sources, certificate, key and CA.' >&2; exit 2; }
  python3 - "$LAN" "$SOURCES" <<'PY'
import ipaddress,sys
ip=ipaddress.ip_address(sys.argv[1])
if not (ip.is_private and not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified): raise SystemExit("LAN bind must be a specific private unicast address")
for raw in sys.argv[2].split(','):
 n=ipaddress.ip_network(raw,strict=True)
 if n.version != ip.version or not (n.is_private or n.is_loopback) or n.prefixlen < (16 if n.version==4 else 48): raise SystemExit("MCP_ALLOWED_SOURCES contains an invalid network")
PY
  ip -o address show | grep -F " $LAN/" >/dev/null || { echo 'LAN address is not assigned locally.' >&2; exit 1; }
  [[ -z $(ss -H -ltn 'sport = :8765') ]] || { echo 'TCP port 8765 is busy.' >&2; exit 1; }
  openssl x509 -in "$CERT" -noout -checkip "$LAN" >/dev/null && openssl verify -CAfile "$CA" "$CERT" >/dev/null || { echo 'Certificate SAN or CA verification failed.' >&2; exit 1; }
  [[ $(openssl x509 -in "$CERT" -pubkey -noout) == "$(openssl pkey -in "$KEY" -pubout 2>/dev/null)" ]] || { echo 'Certificate and server key do not match.' >&2; exit 1; }
fi
if [[ -n $PREFIX ]]; then
  echo 'DRY RUN: no files, services, users or permissions were changed.'
  printf 'Would transactionally install loopback/LAN=%s; isolate %s, %s and %s; preserve the current service state.\n' "${LAN:-127.0.0.1}" "$FLOW_CONFIG" "$FLOW_UPLOADS" "$SOCKET_DIR"
  exit 0
fi
(( DRY )) && { echo 'DRY RUN: no files, users, permissions, services or firewall rules changed.'; printf 'Would install loopback=%s and enforce ITFlow isolation for %s, %s and %s.\n' "${LAN:-127.0.0.1}" "$FLOW_CONFIG" "$FLOW_UPLOADS" "$SOCKET_DIR"; exit 0; }
source "$HERE/lib.sh"
RELEASE=${RELEASE:-$(date -u +%Y%m%d%H%M%S)}; valid_release_name "$RELEASE" || { echo 'Unsafe release name.' >&2; exit 2; }
[[ ! -e $BASE/current ]] || { echo 'Installation exists; use install.sh again only to apply explicit parameter changes, or use upgrade.sh for a new release.' >&2; exit 1; }
systemd-run --quiet --wait --pipe --property="User=$SERVICE_USER" --property="InaccessiblePaths=$FLOW_ROOT $FLOW_CONFIG $FLOW_UPLOADS $SOCKET_DIR" /bin/sh -c 'test ! -r "$1" && test ! -r "$2" && test ! -d "$3" && test ! -e "$4"' sh "$FLOW_CONFIG" "$FLOW_UPLOADS" "$FLOW_ROOT" "$SOCKET_DIR" || { echo 'systemd mount namespace isolation is unavailable; no changes made.' >&2; exit 1; }
install -d -o root -g root -m 0700 "$META_DIR"
transaction_begin
install -d -o root -g root -m 0755 "$(dirname "$UNIT_FILE")" "$(dirname "$DROPIN")" "$BASE/releases"
getent passwd "$SERVICE_USER" >/dev/null || useradd --system --home "$DATA" --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
getent group "$SERVICE_GROUP" >/dev/null || groupadd --system "$SERVICE_GROUP"
install -d -o root -g root -m 0755 "$BASE" "$BASE/releases"
install -d -o root -g root -m 0700 "$META_DIR"
install -d -o root -g root -m 0755 "$ETC"
install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 "$DATA"
R="$BASE/releases/$RELEASE"; install -d -o root -g root -m 0755 "$R"
python3 -m venv "$R/venv"
"$R/venv/bin/pip" install --no-index --find-links "$HERE/wheelhouse" --require-hashes -r "$HERE/requirements.txt"
shopt -s nullglob; wheel=("$HERE"/*.whl); shopt -u nullglob; ((${#wheel[@]}==1)) || { echo 'Bundle must contain exactly one application wheel.' >&2; exit 1; }
"$R/venv/bin/pip" install --no-index --no-deps "${wheel[0]}"
[[ -e $ETC/server.env ]] || install -o root -g root -m 0644 "$HERE/server.env.example" "$ETC/server.env"
[[ -e $ETC/identities.toml ]] || install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 /dev/null "$ETC/identities.toml"
[[ -e $ETC/itflow-api-key ]] || install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 /dev/null "$ETC/itflow-api-key"
chown root:"$SERVICE_GROUP" "$ETC"; chmod 0710 "$ETC"
chown "$SERVICE_USER:$SERVICE_GROUP" "$ETC/identities.toml" "$ETC/itflow-api-key"; chmod 0600 "$ETC/identities.toml" "$ETC/itflow-api-key"
cp "$HERE/miautrix-itflow-mcp.service" "$UNIT_FILE"
sed -i "s|@RELEASE_EXECUTABLE@|$R/venv/bin/miautrix-itflow-mcp serve|g" "$UNIT_FILE"
printf '[Service]\nExecStart=\nExecStart=%s/venv/bin/miautrix-itflow-mcp serve\nEnvironmentFile=%s/deploy.env\nInaccessiblePaths=%s %s %s /run/mysqld\nExecStartPre=/usr/local/lib/miautrix-itflow-mcp/check-isolation.sh %s %s %s\n' "$R" "$ETC" "$FLOW_ROOT" "$FLOW_CONFIG" "$FLOW_UPLOADS" "$FLOW_CONFIG" "$FLOW_UPLOADS" /run/mysqld > "$DROPIN"
install -d -o root -g root -m 0755 "$(dirname "$(p /usr/local/lib/miautrix-itflow-mcp/check-isolation.sh)")"
cat > "$(p /usr/local/lib/miautrix-itflow-mcp/check-isolation.sh)" <<'SH'
#!/bin/sh
test ! -r "$1" && test ! -r "$2" && test ! -e "$3"
SH
chmod 0755 "$(p /usr/local/lib/miautrix-itflow-mcp/check-isolation.sh)"
install -o root -g root -m 0755 "$HERE/miautrix-itflow-mcp-check" "$(p /usr/local/sbin/miautrix-itflow-mcp-check)"
if [[ -n $LAN ]]; then
  install -d -o root -g root -m 0755 "$ETC/tls"
  install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 "$KEY" "$ETC/tls/server.key"
  install -o root -g root -m 0644 "$CERT" "$ETC/tls/server.crt" "$ETC/tls/client-ca.pem"
  printf 'MCP_BIND=%s\nMCP_ALLOWED_SOURCES=%s\nMCP_ALLOWED_HOSTS=%s:8765\nMCP_TLS_CERT_FILE=%s/tls/server.crt\nMCP_TLS_KEY_FILE=%s/tls/server.key\n' "$LAN" "$SOURCES" "$LAN" "$ETC" "$ETC" > "$ETC/deploy.env"
else
  printf 'MCP_BIND=127.0.0.1\nMCP_ALLOWED_SOURCES=\n' > "$ETC/deploy.env"
fi
chmod 0640 "$ETC/deploy.env"; chown root:"$SERVICE_GROUP" "$ETC/deploy.env"
systemd-analyze verify "$UNIT_FILE"
systemctl daemon-reload
ln -s "$R" "$BASE/current"
if (( TX_WAS_ACTIVE )); then systemctl restart "$UNIT"; load_unit_settings; health_check; fi
transaction_commit
echo 'Installed. Service state preserved; configure server.env, the key and identities before starting it.'
