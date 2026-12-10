#!/usr/bin/env bash
set -euo pipefail

usage() { echo "Usage: install.sh [--dry-run] [--itflow-root PATH] [--itflow-config PATH] [--mariadb-socket PATH] [--lan-address IP --allowed-source CIDR --tls-cert FILE --tls-key FILE --client-ca FILE]"; }
DRY_RUN=0; ITFLOW_ROOT=""; ITFLOW_CONFIG=""; MARIADB_SOCKET=""; LAN_ADDRESS=""; ALLOWED_SOURCE=""; TLS_CERT=""; TLS_KEY=""; CLIENT_CA=""
ROOT_EXPLICIT=0; CONFIG_EXPLICIT=0; SOCKET_EXPLICIT=0
while (($#)); do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --itflow-root) (($# >= 2)) || { usage >&2; exit 2; }; ITFLOW_ROOT=$2; ROOT_EXPLICIT=1; shift 2 ;;
    --itflow-config) (($# >= 2)) || { usage >&2; exit 2; }; ITFLOW_CONFIG=$2; CONFIG_EXPLICIT=1; shift 2 ;;
    --mariadb-socket) (($# >= 2)) || { usage >&2; exit 2; }; MARIADB_SOCKET=$2; SOCKET_EXPLICIT=1; shift 2 ;;
    --lan-address) (($# >= 2)) || { usage >&2; exit 2; }; LAN_ADDRESS=$2; shift 2 ;;
    --allowed-source) (($# >= 2)) || { usage >&2; exit 2; }; ALLOWED_SOURCE=$2; shift 2 ;;
    --tls-cert) (($# >= 2)) || { usage >&2; exit 2; }; TLS_CERT=$2; shift 2 ;;
    --tls-key) (($# >= 2)) || { usage >&2; exit 2; }; TLS_KEY=$2; shift 2 ;;
    --client-ca) (($# >= 2)) || { usage >&2; exit 2; }; CLIENT_CA=$2; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

BASE=/opt/miautrix-itflow-mcp; ETC=/etc/miautrix-itflow-mcp; DATA=/var/lib/miautrix-itflow-mcp
SERVICE_USER=miautrix-itflow-mcp; SERVICE_GROUP=miautrix-itflow-mcp
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RELEASE="${RELEASE:-$(date -u +%Y%m%d%H%M%S)}"
[[ "$RELEASE" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo 'Invalid release name.' >&2; exit 2; }
case "$ROOT/" in */vault/*) echo 'Refusing to package a vault path.' >&2; exit 1;; esac
(( EUID == 0 )) || { echo 'Run as root.' >&2; exit 1; }
shopt -s nullglob; wheels=("$ROOT"/deploy/*.whl); shopt -u nullglob
((${#wheels[@]} == 1)) || { echo 'Release bundle must contain exactly one wheel in deploy/.' >&2; exit 1; }
REQ="$ROOT/deploy/requirements.txt"; [[ -f "$REQ" && -f "$ROOT/deploy/SHA256SUMS" ]] || { echo 'Bundle requirements or checksums are missing.' >&2; exit 1; }
(cd "$ROOT/deploy" && sha256sum --check SHA256SUMS >/dev/null) || { echo 'Release checksum verification failed.' >&2; exit 1; }
missing=()
if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; raise SystemExit(sys.version_info < (3,12))'; then missing+=("python3 >= 3.12"); fi
python3 -c 'import ensurepip' >/dev/null 2>&1 || missing+=("python3-venv")
for tool in sqlite3 curl; do command -v "$tool" >/dev/null 2>&1 || missing+=("$tool"); done
if ((${#missing[@]})); then
  echo 'Missing prerequisites:' >&2; printf '  %s\n' "${missing[@]}" >&2
  echo 'Install them with: apt-get update && apt-get install -y python3 python3-venv sqlite3 curl' >&2
  exit 1
fi
if [[ -n "$LAN_ADDRESS$ALLOWED_SOURCE$TLS_CERT$TLS_KEY$CLIENT_CA" ]]; then
  [[ -n "$LAN_ADDRESS" && -n "$ALLOWED_SOURCE" && -n "$TLS_CERT" && -n "$TLS_KEY" && -n "$CLIENT_CA" ]] || { echo 'LAN mode requires address, source CIDR, TLS certificate, TLS key and public CA certificate.' >&2; exit 2; }
  command -v ip >/dev/null && command -v ss >/dev/null && command -v openssl >/dev/null && command -v nft >/dev/null || { echo 'LAN mode prerequisites missing. Install with: apt-get update && apt-get install -y iproute2 openssl nftables' >&2; exit 1; }
  python3 - "$LAN_ADDRESS" "$ALLOWED_SOURCE" <<'PY'
import ipaddress, sys
address = ipaddress.ip_address(sys.argv[1])
network = ipaddress.ip_network(sys.argv[2], strict=False)
if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local:
    raise SystemExit("LAN address must be a specific private unicast address")
if address.version != network.version:
    raise SystemExit("LAN address and allowed source CIDR must use the same IP family")
PY
  ip -o address show | grep -F " $LAN_ADDRESS/" >/dev/null || { echo 'LAN address is not assigned to a local interface.' >&2; exit 1; }
  [[ -z "$(ss -H -ltn "sport = :8765")" ]] || { echo 'TCP port 8765 is already in use.' >&2; exit 1; }
  [[ -r "$TLS_CERT" && -r "$TLS_KEY" && -r "$CLIENT_CA" ]] || { echo 'TLS certificate, service key and public CA certificate must be readable.' >&2; exit 1; }
  openssl x509 -in "$TLS_CERT" -noout -checkip "$LAN_ADDRESS" >/dev/null || { echo 'TLS certificate SAN does not contain the LAN IP.' >&2; exit 1; }
  openssl verify -CAfile "$CLIENT_CA" "$TLS_CERT" >/dev/null || { echo 'TLS certificate chain does not verify against the supplied CA certificate.' >&2; exit 1; }
  [[ "$(openssl x509 -in "$TLS_CERT" -pubkey -noout)" == "$(openssl pkey -in "$TLS_KEY" -pubout 2>/dev/null)" ]] || { echo 'TLS certificate and private key do not match.' >&2; exit 1; }
  if [[ "$LAN_ADDRESS" == *:* ]]; then nft_family=ip6; else nft_family=ip; fi
  python3 - "$LAN_ADDRESS" "$ALLOWED_SOURCE" <<'PY'
import ipaddress, sys
address = ipaddress.ip_address(sys.argv[1])
network = ipaddress.ip_network(sys.argv[2], strict=False)
if not network.is_private or network.is_unspecified or network.is_loopback or network.is_link_local:
    raise SystemExit("Allowed source must be a private, specific network")
PY
  nft -c -f - <<EOF
table inet miautrix_mcp {
 chain input {
  type filter hook input priority -10; policy accept;
  $nft_family daddr $LAN_ADDRESS tcp dport 8765 $nft_family saddr $ALLOWED_SOURCE accept
  $nft_family daddr $LAN_ADDRESS tcp dport 8765 drop
 }
}
EOF
fi

[[ -f "$ROOT/deploy/TARGET" && -d "$ROOT/deploy/wheelhouse" ]] || { echo 'Bundle target manifest or wheelhouse is missing.' >&2; exit 1; }
TARGET_PYTHON=$(sed -n 's/^python=//p' "$ROOT/deploy/TARGET"); TARGET_ARCH=$(sed -n 's/^architecture=//p' "$ROOT/deploy/TARGET")
[[ "$TARGET_PYTHON" == 3.13 && ( "$TARGET_ARCH" == x86_64 || "$TARGET_ARCH" == aarch64 ) ]] || { echo 'Unsupported or malformed bundle target.' >&2; exit 1; }
[[ "$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" == "$TARGET_PYTHON" ]] || { echo "Bundle requires Python $TARGET_PYTHON; no changes were made." >&2; exit 1; }
[[ "$(uname -m)" == "$TARGET_ARCH" ]] || { echo "Bundle requires architecture $TARGET_ARCH; no changes were made." >&2; exit 1; }

# Discover defaults but require an explicit confirmation whenever autodetection is ambiguous.
if [[ -z "$ITFLOW_ROOT" ]]; then
  for candidate in /var/www/html/itflow /var/www/itflow /srv/itflow; do [[ -f "$candidate/config.php" ]] && { ITFLOW_ROOT=$candidate; break; }; done
fi
[[ -n "$ITFLOW_CONFIG" ]] || { [[ -n "$ITFLOW_ROOT" ]] && ITFLOW_CONFIG="$ITFLOW_ROOT/config.php"; }
[[ -n "$MARIADB_SOCKET" ]] || { for candidate in /run/mysqld/mysqld.sock /var/run/mysqld/mysqld.sock; do [[ -S "$candidate" ]] && { MARIADB_SOCKET=$candidate; break; }; done; }
[[ -n "$ITFLOW_ROOT" && -d "$ITFLOW_ROOT" && -n "$ITFLOW_CONFIG" && -f "$ITFLOW_CONFIG" && -n "$MARIADB_SOCKET" ]] || {
  echo 'Could not identify ITFlow web root, config.php and MariaDB socket; specify all three paths.' >&2; exit 1;
}
for path in "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET"; do [[ "$path" = /* && -e "$path" ]] || { echo "Invalid protected path: $path" >&2; exit 1; }; done
case "$ITFLOW_ROOT$ITFLOW_CONFIG$MARIADB_SOCKET" in *[[:space:]]*) echo 'Protected paths cannot contain whitespace.' >&2; exit 1;; esac
if (( ! ROOT_EXPLICIT || ! CONFIG_EXPLICIT || ! SOCKET_EXPLICIT )); then
  printf 'Detected paths to isolate:\n  web root: %s\n  config.php: %s\n  MariaDB socket: %s\n' "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET"
  if (( ! DRY_RUN )); then
    [[ -r /dev/tty ]] || { echo 'Specify all three protected paths explicitly when no terminal is available.' >&2; exit 1; }
    read -r -p 'Confirm these are ITFlow paths and may be hidden from the MCP service? Type yes: ' confirmation </dev/tty
    [[ "$confirmation" == yes ]] || { echo 'Path confirmation refused.' >&2; exit 1; }
  fi
fi
if [[ -e "$BASE/current" || -L "$BASE/current" ]]; then echo 'Existing installation detected; install.sh will preserve it. Use upgrade.sh for a release change.'; exit 0; fi

if (( DRY_RUN )); then
  echo 'DRY RUN: no files, users, directories, services or permissions will be changed.'
  printf 'Would create dedicated user, install checked wheel from requirements with hashes, install service, and deny access to:\n  %s\n  %s\n  %s\n' "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET"
  echo 'Would probe systemd mount-namespace protections; installation stops if any ITFlow path remains readable.'
  [[ -z "$LAN_ADDRESS" ]] || echo "Would bind TLS only to $LAN_ADDRESS and allow source $ALLOWED_SOURCE through an isolated nftables chain."
  exit 0
fi

# Probe required mount namespace and kernel protections before creating users or files.
if ! systemd-run --quiet --wait --pipe --property="InaccessiblePaths=$ITFLOW_ROOT $ITFLOW_CONFIG $MARIADB_SOCKET" --property=ProtectSystem=strict --property=ProtectHome=yes --property=PrivateTmp=yes --property=ProtectKernelTunables=yes --property=ProtectKernelModules=yes --property=ProtectKernelLogs=yes --property=ProtectControlGroups=yes --property=RestrictNamespaces=yes --property=LockPersonality=yes --property=MemoryDenyWriteExecute=yes --property=SystemCallArchitectures=native --property='SystemCallFilter=@system-service' --property='SystemCallFilter=~@privileged @resources' --property='RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6' --property=CapabilityBoundingSet= /bin/sh -c 'for p do test ! -r "$p" || exit 42; done' sh "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET"; then
  echo 'Required systemd mount namespace protections are unavailable or paths remain accessible; installation stopped before changing files.' >&2
  exit 1
fi
systemd-analyze verify "$ROOT/deploy/miautrix-itflow-mcp.service" || { echo 'systemd rejected the release unit; installation stopped before changing files.' >&2; exit 1; }

getent passwd "$SERVICE_USER" >/dev/null || useradd --system --home "$DATA" --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
id -nG "$SERVICE_USER" | tr ' ' '\n' | grep -qx www-data && { echo 'Service account unexpectedly belongs to www-data.' >&2; exit 1; }
install -d -o root -g root -m 0755 "$BASE" "$BASE/releases"
install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 "$ETC"
install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 "$DATA"
RELEASE_DIR="$BASE/releases/$RELEASE"; install -d -o root -g root -m 0755 "$RELEASE_DIR"
python3 -m venv "$RELEASE_DIR/venv"
  "$RELEASE_DIR/venv/bin/pip" install --no-index --find-links "$ROOT/deploy/wheelhouse" --require-hashes -r "$REQ"
"$RELEASE_DIR/venv/bin/pip" install --no-index --no-deps "$wheels"

if [[ ! -e "$ETC/server.env" ]]; then install -o root -g "$SERVICE_GROUP" -m 0640 "$ROOT/deploy/server.env.example" "$ETC/server.env"; fi
if [[ ! -e "$ETC/identities.toml" ]]; then install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 /dev/null "$ETC/identities.toml"; fi
if [[ ! -e "$ETC/itflow-api-key" ]]; then install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 /dev/null "$ETC/itflow-api-key"; fi
chmod 0710 "$ETC"; chown root:"$SERVICE_GROUP" "$ETC"
chmod 0600 "$ETC/identities.toml" "$ETC/itflow-api-key"; chown "$SERVICE_USER:$SERVICE_GROUP" "$ETC/identities.toml" "$ETC/itflow-api-key"

install -o root -g root -m 0644 "$ROOT/deploy/miautrix-itflow-mcp.service" /etc/systemd/system/miautrix-itflow-mcp.service
install -d -o root -g root -m 0755 /etc/systemd/system/miautrix-itflow-mcp.service.d
printf '[Service]\nEnvironment=MCP_IDENTITIES_FILE=%s/identities.toml\nEnvironment=ITFLOW_API_KEY_FILE=%s/itflow-api-key\nInaccessiblePaths=%s %s %s\n' "$ETC" "$ETC" "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET" > /etc/systemd/system/miautrix-itflow-mcp.service.d/20-itflow-isolation.conf
if [[ -n "$LAN_ADDRESS" ]]; then
  install -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0600 "$TLS_KEY" "$ETC/server-key.pem"
  install -o root -g root -m 0644 "$TLS_CERT" "$ETC/server-cert.pem"
  install -o root -g root -m 0644 "$CLIENT_CA" "$ETC/client-ca.pem"
  if [[ "$LAN_ADDRESS" == *:* ]]; then LAN_HOST="[$LAN_ADDRESS]"; else LAN_HOST=$LAN_ADDRESS; fi
  printf 'MCP_BIND=%s\nMCP_ALLOWED_HOSTS=%s:8765\nMCP_TLS_CERT_FILE=%s/server-cert.pem\nMCP_TLS_KEY_FILE=%s/server-key.pem\n' "$LAN_ADDRESS" "$LAN_HOST" "$ETC" "$ETC" > "$ETC/lan.env"
  chown root:"$SERVICE_GROUP" "$ETC/lan.env"; chmod 0640 "$ETC/lan.env"
  printf 'EnvironmentFile=%s/lan.env\n' "$ETC" >> /etc/systemd/system/miautrix-itflow-mcp.service.d/20-itflow-isolation.conf
  cat > "$ETC/mcp-firewall.nft" <<EOF
table inet miautrix_mcp {
 chain input {
  type filter hook input priority -10; policy accept;
  $nft_family daddr $LAN_ADDRESS tcp dport 8765 $nft_family saddr $ALLOWED_SOURCE accept
  $nft_family daddr $LAN_ADDRESS tcp dport 8765 drop
 }
}
EOF
  chmod 0600 "$ETC/mcp-firewall.nft"; chown root:root "$ETC/mcp-firewall.nft"
  nft -c -f "$ETC/mcp-firewall.nft" || { echo 'nftables rejected the isolated MCP ACL.' >&2; exit 1; }
  cat > /etc/systemd/system/miautrix-mcp-firewall.service <<EOF
[Unit]
Description=Ingress allowlist for Miautrix ITFlow MCP
Before=miautrix-itflow-mcp.service
After=nftables.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=-/usr/sbin/nft delete table inet miautrix_mcp
ExecStart=/usr/sbin/nft -f $ETC/mcp-firewall.nft

[Install]
WantedBy=multi-user.target
EOF
  printf '[Unit]\nRequires=miautrix-mcp-firewall.service\nAfter=miautrix-mcp-firewall.service\n' >> /etc/systemd/system/miautrix-itflow-mcp.service.d/20-itflow-isolation.conf
  chmod 0644 /etc/systemd/system/miautrix-mcp-firewall.service
fi
chmod 0644 /etc/systemd/system/miautrix-itflow-mcp.service.d/20-itflow-isolation.conf
systemd-analyze verify /etc/systemd/system/miautrix-itflow-mcp.service || { echo 'systemd rejected the unit; installation stopped.' >&2; exit 1; }
if ! systemd-run --quiet --wait --pipe --property="User=$SERVICE_USER" --property="InaccessiblePaths=$ITFLOW_ROOT $ITFLOW_CONFIG $MARIADB_SOCKET" /bin/sh -c 'for p do test ! -r "$p" || exit 42; done' sh "$ITFLOW_ROOT" "$ITFLOW_CONFIG" "$MARIADB_SOCKET"; then
  echo 'Mount namespace isolation is unsupported or incomplete; installation stopped before service start.' >&2; exit 1
fi
systemctl daemon-reload
if [[ -n "$LAN_ADDRESS" ]]; then
  if ! systemctl enable --now miautrix-mcp-firewall.service; then
    echo 'Ingress firewall could not be activated in this LXC; refusing to start the LAN-bound MCP service.' >&2
    exit 1
  fi
fi
ln -s "$RELEASE_DIR" "$BASE/current"
echo 'Installed in read-only mode. The service remains stopped until configuration passes the documented check.'
