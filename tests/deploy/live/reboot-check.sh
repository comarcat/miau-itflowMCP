#!/usr/bin/env bash
set -euo pipefail

[[ "$(hostname)" == "miau-itflow-test" && "$(id -u)" == 0 ]] || {
  echo "Refusing: reboot checks run as root inside miau-itflow-test only." >&2
  exit 2
}

MODE="${1:-}"
WORK=/root/mcp-deploy-reboot-check
DEPLOY=/var/lib/miautrix-itflow-mcp-deploy
ETC=/etc/miautrix-itflow-mcp
STATE=/var/lib/miautrix-itflow-mcp
BASE=/opt/miautrix-itflow-mcp
UNIT=/etc/systemd/system/miautrix-itflow-mcp.service
SERVICE=miautrix-itflow-mcp.service
HOST=mcp-flow.miautrix.tech

case "$MODE" in
  prepare)
    BUNDLE="${2:-}"
    [[ -n "$BUNDLE" && -d "$BUNDLE" ]] || {
      echo "Usage: reboot-check.sh prepare DEPLOY_BUNDLE" >&2
      exit 2
    }
    [[ ! -e "$BASE" && ! -e "$ETC" && ! -e "$UNIT" ]] || {
      echo "Refusing: the disposable deployment is not clean." >&2
      exit 2
    }
    mkdir -m 0700 "$WORK"
    cd "$BUNDLE"
    python3 -B -I mcp_deploy.py preflight
    python3 -B -I mcp_deploy.py install --bundle "$BUNDLE"
    python3 - "$ETC/server.env" "$STATE" <<'PY'
import hashlib
import os
import pwd
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
state = Path(sys.argv[2])
identity_path = state / "identities.toml"
api_key_path = state / "itflow-api-key"
api_key_path.write_text("obviously-fake-itflow-key\n")
identity_path.write_text(
    '[[identity]]\nname = "reboot-test"\nrole = "reader"\n'
    f'token_sha256 = "{hashlib.sha256(b"obviously-fake-token").hexdigest()}"\n'
    'client_ids = [0]\n'
)
account = pwd.getpwnam("miautrix-itflow-mcp")
for path in (api_key_path, identity_path):
    os.chown(path, account.pw_uid, account.pw_gid)
    os.chmod(path, 0o600)
values = {
    "ITFLOW_BASE_URL": "http://127.0.0.1",
    "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
    "ITFLOW_API_KEY_FILE": str(api_key_path),
    "MCP_IDENTITIES_FILE": str(identity_path),
    "MCP_ALLOWED_CLIENT_IDS": "0",
    "MCP_DB_PATH": str(state / "operations.sqlite3"),
    "MCP_TRANSPORT": "http",
    "MCP_READ_ONLY": "true",
}
lines = env_path.read_text().splitlines()
for key, value in values.items():
    lines = [f"{key}={value}" if line.startswith(f"{key}=") else line for line in lines]
env_path.write_text("\n".join(lines) + "\n")
PY
    openssl req -x509 -newkey rsa:2048 -nodes -keyout "$WORK/root.key" \
      -out "$WORK/root.crt" -days 3 -subj "/CN=Disposable reboot test root" \
      -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
      -addext "keyUsage=critical,keyCertSign,cRLSign"
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/first.key"
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/second.key"
    chmod 0600 "$WORK"/*.key
    for pair in first second; do
      printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
        'keyUsage=critical,digitalSignature,keyEncipherment' \
        'extendedKeyUsage=serverAuth' "subjectAltName=DNS:$HOST" > "$WORK/$pair.ext"
      openssl req -new -key "$WORK/$pair.key" -subj "/CN=$HOST" \
        -out "$WORK/$pair.csr"
      openssl x509 -req -in "$WORK/$pair.csr" -CA "$WORK/root.crt" \
        -CAkey "$WORK/root.key" -CAcreateserial -days 3 -sha256 \
        -extfile "$WORK/$pair.ext" -out "$WORK/$pair.crt"
    done
    python3 -B -I "$BUNDLE/mcp_deploy.py" configure-public-tls --bind 127.0.0.1 \
      --allowed-sources 127.0.0.1/32 --cert "$WORK/first.crt" --key "$WORK/first.key"
    python3 -B -I "$BUNDLE/mcp_deploy.py" start
    systemctl is-active --quiet "$SERVICE"
    python3 -B -I - "$WORK/second.crt" "$WORK/second.key" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "/opt/miautrix-itflow-mcp/current")
from mcp_deploy import System, prepare_tls_generation

system = System()
previous = system.p.tls_current.resolve(strict=True).name
system.mark(
    "configure-public-tls",
    desired="public-tls",
    previous="public-tls",
    was_active=True,
    phase="service-starting",
    backup={"previous_generation": previous},
)
new_generation = prepare_tls_generation(
    system, Path(sys.argv[1]).read_bytes(), Path(sys.argv[2]).read_bytes()
)
system.replace_link(system.p.tls_current, new_generation)
PY
    systemctl stop "$SERVICE"
    [[ -f "$DEPLOY/interrupted.json" ]]
    systemctl is-enabled --quiet "$SERVICE"
    echo "PASS prepared a complete TLS generation and durable interrupted-rotation record"
    ;;
  verify)
    [[ -f "$DEPLOY/interrupted.json" && -f "$WORK/root.crt" ]] || {
      echo "The interrupted-rotation fixture did not survive the distro restart." >&2
      exit 1
    }
    LAN_IP="$(ip -4 -o addr show dev eth0 scope global | awk '{print $4; exit}' | cut -d/ -f1)"
    [[ -n "$LAN_IP" ]] || { echo "No eth0 address is available after restart." >&2; exit 1; }
    sed -i '/[[:space:]]mcp-flow\.miautrix\.tech\([[:space:]]\|$\)/d' /etc/hosts
    printf '%s %s # disposable reboot check\n' "$LAN_IP" "$HOST" >> /etc/hosts
    systemctl is-active --quiet "$SERVICE"
    [[ "$(systemctl show --property=NRestarts --value "$SERVICE")" == 0 ]]
    health_ok=false
    for attempt in {1..30}; do
      if curl --cacert "$WORK/root.crt" --fail --silent \
        --resolve "$HOST:8765:127.0.0.1" "https://$HOST:8765/healthz" \
        | grep -q '"status":"ok"'; then
        health_ok=true
        break
      fi
      sleep 0.2
    done
    [[ "$health_ok" == true ]]
    [[ -f "$DEPLOY/interrupted.json" ]]
    echo "PASS distro restart started the service with an interrupted TLS record; health is ok"
    python3 -B -I "$BASE/current/mcp_deploy.py" clear-interrupted
    python3 -B -I "$BASE/current/mcp_deploy.py" uninstall --yes
    rm -rf -- "$WORK"
    [[ ! -e "$BASE" && ! -e "$UNIT" ]]
    echo "PASS reboot fixture cleaned from the disposable distro"
    ;;
  *)
    echo "Usage: reboot-check.sh prepare DEPLOY_BUNDLE | verify" >&2
    exit 2
    ;;
esac
