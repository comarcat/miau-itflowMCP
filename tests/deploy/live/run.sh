#!/usr/bin/env bash
set -euo pipefail

[[ "$(hostname)" == "miau-itflow-test" ]] || {
  echo "Refusing: live deployment tests only run in miau-itflow-test." >&2
  exit 2
}
[[ "$(id -u)" == "0" ]] || {
  echo "Run this script as root inside miau-itflow-test only." >&2
  exit 2
}
[[ "$PWD" == /root/* ]] || {
  echo "Run from a bundle staged below /root in miau-itflow-test." >&2
  exit 2
}
BUNDLE="${1:-}"
[[ -n "$BUNDLE" && -d "$BUNDLE" ]] || {
  echo "Usage: tests/deploy/live/run.sh BUNDLE_DEPLOY_DIRECTORY" >&2
  exit 2
}
DEPLOYER="$BUNDLE/mcp_deploy.py"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_USER=miautrix-itflow-mcp
BASE=/opt/miautrix-itflow-mcp
ETC=/etc/miautrix-itflow-mcp
STATE=/var/lib/miautrix-itflow-mcp
TLS_CURRENT="$ETC/tls/current"
DEPLOY_STATE=/var/lib/miautrix-itflow-mcp-deploy
UNIT=/etc/systemd/system/miautrix-itflow-mcp.service
FIXTURE=/var/www/itflow
SOCKET_DIR=/run/mysqld
WORK="$(mktemp -d /root/mcp-deploy-live.XXXXXX)"
BAD_SOURCE=""
ITFLOW_STUB_PID=""
cp /etc/hosts "$WORK/hosts.before"
cleanup() {
  if [[ -n "$ITFLOW_STUB_PID" ]]; then
    kill "$ITFLOW_STUB_PID" 2>/dev/null || true
    wait "$ITFLOW_STUB_PID" 2>/dev/null || true
  fi
  if [[ -f "$WORK/hosts.before" ]]; then
    cat "$WORK/hosts.before" > /etc/hosts
  fi
  if [[ -n "$BAD_SOURCE" ]]; then
    ip address del "$BAD_SOURCE/32" dev lo 2>/dev/null || true
  fi
  rm -rf -- "$WORK"
}
trap cleanup EXIT

[[ ! -e "$BASE" && ! -e "$ETC" && ! -e "$UNIT" ]] || {
  echo "Refusing: clean the previous test deployment before starting." >&2
  exit 2
}
[[ -f "$FIXTURE/config.php" && -d "$FIXTURE/uploads" && -d "$SOCKET_DIR" ]] || {
  echo "Test ITFlow and MariaDB fixtures are missing." >&2
  exit 2
}

fixture_before="$WORK/itflow.before"
{
  find "$FIXTURE" -printf '%y %m %u:%g %p\n'
  find "$FIXTURE" -type f -exec sha256sum {} +
} | sort > "$fixture_before"
mariadb_pid_before="$(systemctl show --property=MainPID --value mariadb.service)"
mariadb_start_before="$(awk '{print $22}' "/proc/$mariadb_pid_before/stat")"

cd "$BUNDLE"
sha256sum --check SHA256SUMS
python3 -B -I "$DEPLOYER" preflight
echo "PASS preflight"

python3 -B -I "$DEPLOYER" install --bundle "$BUNDLE"
current_before="$(readlink "$BASE/current")"
[[ -f "$BASE/current/mcp_deploy.py" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/mcp_deploy.py")" == "644:root" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/unit.service")" == "644:root" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/check-isolation.py")" == "755:root" ]]
unit_before="$(sha256sum "$UNIT" | cut -d ' ' -f 1)"
python3 -B -I "$DEPLOYER" install --bundle "$BUNDLE"
[[ "$(readlink "$BASE/current")" == "$current_before" ]]
[[ "$(sha256sum "$UNIT" | cut -d ' ' -f 1)" == "$unit_before" ]]
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "The service should still be stopped after install." >&2
  exit 1
fi
echo "PASS fresh install and idempotent re-run; service remained stopped"
if python3 -B -I "$DEPLOYER" rollback; then
  echo "Rollback without a previous release unexpectedly succeeded." >&2
  exit 1
fi
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
echo "PASS refused rollback left no interrupted marker"

python3 - "$ETC/server.env" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
values = {
    "ITFLOW_BASE_URL": "http://127.0.0.1",
    "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
    "ITFLOW_TIMEOUT_SECONDS": "3",
    "ITFLOW_API_KEY_FILE": "/var/lib/miautrix-itflow-mcp/itflow-api-key",
    "MCP_IDENTITIES_FILE": "/var/lib/miautrix-itflow-mcp/identities.toml",
    "MCP_ALLOWED_CLIENT_IDS": "0",
    "MCP_DB_PATH": "/var/lib/miautrix-itflow-mcp/operations.sqlite3",
    "MCP_TRANSPORT": "http",
    "MCP_READ_ONLY": "true",
}
lines = path.read_text().splitlines()
for key, value in values.items():
    found = False
    for index, line in enumerate(lines):
        if line.startswith(key + "="):
            lines[index] = f"{key}={value}"
            found = True
    if not found:
        lines.append(f"{key}={value}")
path.write_text("\n".join(lines) + "\n")
path.chmod(0o600)
PY

runuser -u "$SERVICE_USER" -- python3 - <<'PY'
import hashlib
from pathlib import Path

state = Path("/var/lib/miautrix-itflow-mcp")
token_hash = hashlib.sha256(b"test-only-token").hexdigest()
key = state / "itflow-api-key"
key.write_text("fake-test-api-key-not-a-real-secret\n")
key.chmod(0o600)
identity = state / "identities.toml"
identity.write_text(
    "[[identity]]\n"
    'name = "test-reader"\n'
    'role = "reader"\n'
    f'token_sha256 = "{token_hash}"\n'
    "client_ids = [0]\n"
)
identity.chmod(0o600)
PY

python3 - "$ETC/server.env" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
path.write_text(path.read_text().replace("MCP_ALLOWED_CLIENT_IDS=0\n", "MCP_ALLOWED_CLIENT_IDS=invalid\n"))
PY
if python3 -B -I "$DEPLOYER" check; then
  echo "Invalid configuration unexpectedly passed check." >&2
  exit 1
fi
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "The service must remain stopped after the invalid configuration check." >&2
  exit 1
fi
python3 - "$ETC/server.env" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
path.write_text(path.read_text().replace("MCP_ALLOWED_CLIENT_IDS=invalid\n", "MCP_ALLOWED_CLIENT_IDS=0\n"))
PY
python3 -B -I "$DEPLOYER" check
echo "PASS service-user check rejects invalid configuration and accepts valid configuration"

# H7: follow the disposable runbook sequence with a local test CA and no real DNS.
LAN_CIDR="$(ip -4 -o addr show dev eth0 scope global | awk '{print $4; exit}')"
[[ -n "$LAN_CIDR" ]] || { echo "No private test interface address is available." >&2; exit 1; }
LAN_IP="${LAN_CIDR%/*}"
wait_public_health() {
  for attempt in {1..30}; do
    if curl --cacert "$WORK/pki/test-ca.crt" --fail --silent \
      --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
      https://mcp-flow.miautrix.tech:8765/healthz \
      | grep -q '"status":"ok"'; then
      return 0
    fi
    sleep 0.2
  done
  return 1
}
ALLOWED_SOURCES="$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$LAN_CIDR")"
mkdir -m 0700 "$WORK/h7-pki"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/h7-pki/root.key"
chmod 0600 "$WORK/h7-pki/root.key"
openssl req -x509 -new -key "$WORK/h7-pki/root.key" -sha256 -days 3 \
  -subj "/CN=Miautrix H7 disposable root" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" -out "$WORK/h7-pki/root.crt"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/h7-pki/server.key"
chmod 0600 "$WORK/h7-pki/server.key"
printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
  'keyUsage=critical,digitalSignature,keyEncipherment' \
  'extendedKeyUsage=serverAuth' \
  'subjectAltName=DNS:mcp-flow.miautrix.tech' > "$WORK/h7-pki/server.ext"
openssl req -new -key "$WORK/h7-pki/server.key" \
  -subj '/CN=mcp-flow.miautrix.tech' -out "$WORK/h7-pki/server.csr"
openssl x509 -req -in "$WORK/h7-pki/server.csr" \
  -CA "$WORK/h7-pki/root.crt" -CAkey "$WORK/h7-pki/root.key" -CAcreateserial \
  -days 3 -sha256 -extfile "$WORK/h7-pki/server.ext" -out "$WORK/h7-pki/server.crt"
sed -i '/[[:space:]]mcp-flow\.miautrix\.tech\([[:space:]]\|$\)/d' /etc/hosts
printf '%s mcp-flow.miautrix.tech # temporary MCP H7 test\n' "$LAN_IP" >> /etc/hosts
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/h7-pki/server.crt" \
  --key "$WORK/h7-pki/server.key" | tee "$WORK/h7-configure.out"
echo 'H7 configure-public-tls: exit=0'
python3 -B -I "$DEPLOYER" start | tee "$WORK/h7-start.out"
echo 'H7 start: exit=0'
h7_response="$(curl --cacert "$WORK/h7-pki/root.crt" --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz)"
printf 'H7 trusted HTTPS response: %s\n' "$h7_response"
[[ "$h7_response" == '{"status":"ok"}' ]]
if curl --silent --output /dev/null --max-time 5 \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz; then
  echo 'H7 curl without --cacert unexpectedly trusted the disposable CA.' >&2
  exit 1
fi
echo 'H7 curl without --cacert: failed as expected'
systemctl stop miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" clear-interrupted
python3 -B -I "$DEPLOYER" set-network --loopback
python3 -B -I "$DEPLOYER" start
echo 'PASS H7 clean install, TLS before first start, trusted local health and unchanged system trust'

systemctl is-active --quiet miautrix-itflow-mcp.service
[[ "$(systemctl is-enabled miautrix-itflow-mcp.service)" == "enabled" ]]
curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
service_pid="$(systemctl show --property=MainPID --value miautrix-itflow-mcp.service)"
[[ -n "$service_pid" && -e "/proc/$service_pid" ]]
[[ "$(stat -c '%a:%U' "$STATE/itflow-api-key")" == "600:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%U' "$STATE/identities.toml")" == "600:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%U' "$STATE")" == "700:$SERVICE_USER" ]]
echo "PASS service start, /healthz and secret ownership"

systemctl show --property=ExecStartPre --property=InaccessiblePaths --property=User \
  miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" status | tee "$WORK/status"
grep -q 'isolation=verified' "$WORK/status"
systemctl restart mariadb.service
systemctl is-active --quiet mariadb.service
restarted_mariadb_pid="$(systemctl show --property=MainPID --value mariadb.service)"
restarted_mariadb_start="$(awk '{print $22}' "/proc/$restarted_mariadb_pid/stat")"
[[ "$restarted_mariadb_pid" != "$mariadb_pid_before" || "$restarted_mariadb_start" != "$mariadb_start_before" ]]
systemctl restart miautrix-itflow-mcp.service
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" status | grep -q 'isolation=verified'
echo "PASS isolation of config.php, uploads and MariaDB sockets across MariaDB restart"

cp -a "$BUNDLE" "$WORK/bundle-v2"
printf 'variant=healthy-upgrade\n' >> "$WORK/bundle-v2/TARGET"
(cd "$WORK/bundle-v2" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -B -I "$DEPLOYER" upgrade --bundle "$WORK/bundle-v2"
python3 -B -I "$DEPLOYER" upgrade --bundle "$WORK/bundle-v2"
echo "PASS same-bundle upgrade is idempotent"
current_after_upgrade="$(readlink "$BASE/current")"
[[ "$current_after_upgrade" != "$current_before" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
systemctl show --property=ExecStart --property=FragmentPath miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" check
echo "PASS healthy upgrade activated a distinct release"

python3 -B -I "$DEPLOYER" rollback
[[ "$(readlink "$BASE/current")" == "$current_before" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" check
echo "PASS same-schema rollback restored the previous release"

cp -a "$BUNDLE" "$WORK/bundle-stopped-upgrade"
printf 'variant=stopped-upgrade\n' >> "$WORK/bundle-stopped-upgrade/TARGET"
(cd "$WORK/bundle-stopped-upgrade" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
systemctl stop miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" upgrade --bundle "$WORK/bundle-stopped-upgrade"
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "An upgrade started a service that was stopped before the upgrade." >&2
  exit 1
fi
echo "PASS upgrade preserved the stopped service state"
python3 -B -I "$DEPLOYER" start
systemctl is-active --quiet miautrix-itflow-mcp.service

database_schema() {
  runuser -u "$SERVICE_USER" -- "$BASE/current/venv/bin/python" -I \
    "$BASE/current/database_helper.py" schema --state-dir "$STATE" \
    --database "$STATE/operations.sqlite3"
}

check_failed_upgrade_recovery() {
  local variant="$1"
  local previous="$2"
  local old_schema="$3"
  if [[ "$variant" == crash ]]; then
    python3 -B -I "$SCRIPT_DIR/assert-stopped-backup.py" "$DEPLOYER" "$WORK/$variant"
  elif python3 -B -I "$DEPLOYER" upgrade --bundle "$WORK/$variant"; then
    echo "The $variant test bundle unexpectedly upgraded." >&2
    exit 1
  fi
  [[ "$(readlink "$BASE/current")" == "$previous" ]]
  systemctl is-active --quiet miautrix-itflow-mcp.service
  curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
  python3 -B -I "$DEPLOYER" check
  [[ "$(database_schema)" == "$old_schema" ]]
  echo "PASS failed $variant upgrade restored code, database and active service"
  python3 -B -I "$DEPLOYER" clear-interrupted
}

current_stable="$(readlink "$BASE/current")"
schema_stable="$(database_schema)"
for variant in crash health-fail migration-fail; do
  python3 -B -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/$variant" "$variant"
  (cd "$WORK/$variant" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
  check_failed_upgrade_recovery "$variant" "$current_stable" "$schema_stable"
done

python3 -B -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/migration-success" migration-success
(cd "$WORK/migration-success" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -B -I "$DEPLOYER" upgrade --bundle "$WORK/migration-success"
[[ "$(database_schema)" != "$schema_stable" ]]
if python3 -B -I "$DEPLOYER" rollback; then
  echo "A schema-changing rollback unexpectedly proceeded without --yes." >&2
  exit 1
fi
python3 -B -I "$DEPLOYER" clear-interrupted
for backup_number in {1..14}; do
  : "$backup_number"
  python3 -B -I "$DEPLOYER" backup >/dev/null
  sleep 1
done
python3 -B -I - "$DEPLOY_STATE/rollback.json" "$BASE/current/venv/bin/python" \
  "$BASE/current/database_helper.py" "$STATE" "$STATE/operations.sqlite3" \
  "$SERVICE_USER" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

record = json.loads(Path(sys.argv[1]).read_text())
target = record["backup"]
result = subprocess.run(
    [
        "runuser", "-u", sys.argv[6], "--", sys.argv[2], "-I", sys.argv[3],
        "list", "--state-dir", sys.argv[4], "--database", sys.argv[5],
    ],
    check=True,
    capture_output=True,
    text=True,
)
assert target in json.loads(result.stdout)["backups"], "rollback backup was pruned"
print(f"14 newer backups retained rollback target {target}")
PY
python3 -B -I "$DEPLOYER" rollback --yes
[[ "$(readlink "$BASE/current")" == "$current_stable" ]]
[[ "$(database_schema)" == "$schema_stable" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" check
echo "PASS 14 backups retained the schema-changing rollback target"

python3 -B -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/start-health-fail" health-fail
(cd "$WORK/start-health-fail" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -B -I "$DEPLOYER" install --bundle "$WORK/start-health-fail"
good_current="$(readlink "$BASE/current")"
bad_digest="$(sha256sum "$WORK/start-health-fail/SHA256SUMS" | cut -d ' ' -f 1)"
systemctl stop miautrix-itflow-mcp.service
ln -sfn "$BASE/releases/release-${bad_digest:0:16}" "$BASE/current"
if python3 -B -I "$DEPLOYER" start; then
  echo "A service that returned HTTP 503 unexpectedly passed start." >&2
  exit 1
fi
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "A failed start left the HTTP 503 process active." >&2
  exit 1
fi
ln -sfn "$good_current" "$BASE/current"
python3 -B -I "$DEPLOYER" start
systemctl is-active --quiet miautrix-itflow-mcp.service
echo "PASS failed start stopped the HTTP 503 process and printed its journal tail"

LAN_CIDR="$(ip -4 -o addr show dev eth0 scope global | awk '{print $4; exit}')"
[[ -n "$LAN_CIDR" ]] || { echo "No private test interface address is available." >&2; exit 1; }
LAN_IP="${LAN_CIDR%/*}"
ALLOWED_SOURCES="$(python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$LAN_CIDR")"
BAD_SOURCE=10.99.99.99
ip address add "$BAD_SOURCE/32" dev lo
mkdir -m 0700 "$WORK/pki"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/pki/test-ca.key"
chmod 0600 "$WORK/pki/test-ca.key"
openssl req -x509 -new -key "$WORK/pki/test-ca.key" -sha256 -days 3 \
  -subj "/CN=Miautrix disposable test CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:1" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "extendedKeyUsage=serverAuth" \
  -addext "subjectAltName=URI:urn:miautrix:disposable-test-ca" \
  -out "$WORK/pki/test-ca.crt"
install -d -o root -g root -m 0755 /usr/local/share/miautrix-itflow-mcp-test
create_server_certificate() {
  local key="$1"
  local certificate="$2"
  local san_ip="$3"
  runuser -u "$SERVICE_USER" -- openssl genpkey -algorithm RSA \
    -pkeyopt rsa_keygen_bits:2048 -out "$key"
  runuser -u "$SERVICE_USER" -- chmod 0600 "$key"
  cat > "$WORK/pki/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:$san_ip
EOF
  runuser -u "$SERVICE_USER" -- openssl req -new -key "$key" \
    -subj "/CN=$san_ip" -outform PEM |
    openssl x509 -req -in - -CA "$WORK/pki/test-ca.crt" \
      -CAkey "$WORK/pki/test-ca.key" -CAcreateserial -out "$certificate" \
      -days 3 -sha256 -extfile "$WORK/pki/server.ext"
  chmod 0644 "$certificate"
}
create_server_certificate "$STATE/lan-server.key" \
  /usr/local/share/miautrix-itflow-mcp-test/server.crt "$LAN_IP"
openssl x509 -in /usr/local/share/miautrix-itflow-mcp-test/server.crt \
  -noout -checkip "$LAN_IP"
[[ "$(stat -c '%a:%U' "$WORK/pki/test-ca.key")" == "600:root" ]]
[[ "$(stat -c '%a:%U' "$STATE/lan-server.key")" == "600:$SERVICE_USER" ]]
python3 -B -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server.crt \
  --key "$STATE/lan-server.key"
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error "https://$LAN_IP:8765/healthz" >/dev/null
unauthorized="$(curl --cacert "$WORK/pki/test-ca.crt" --silent --output /dev/null --write-out '%{http_code}' \
  --request POST --header 'Content-Type: application/json' \
  --header 'Accept: application/json, text/event-stream' --data '{}' \
  "https://$LAN_IP:8765/mcp")"
[[ "$unauthorized" == 401 ]]
disallowed="$(curl --cacert "$WORK/pki/test-ca.crt" --interface "$BAD_SOURCE" --silent --output /dev/null \
  --write-out '%{http_code}' --request POST --header 'Content-Type: application/json' \
  --header 'Accept: application/json, text/event-stream' --data '{}' \
  "https://$LAN_IP:8765/mcp")"
[[ "$disallowed" == 403 ]]
listeners="$(ss -lnt | awk '$4 ~ /:8765$/ { print $4 }')"
if grep -Eq '^(0\.0\.0\.0|\*|\[::\]):8765$' <<< "$listeners"; then
  echo "The MCP port must not bind to a wildcard address." >&2
  exit 1
fi
create_server_certificate "$STATE/lan-server-wrong.key" \
  /usr/local/share/miautrix-itflow-mcp-test/server-wrong.crt 10.99.0.1
if python3 -B -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server-wrong.crt \
  --key "$STATE/lan-server-wrong.key"; then
  echo "A server certificate with the wrong IP SAN was accepted." >&2
  exit 1
fi
grep -q "MCP_BIND=$LAN_IP" "$ETC/network.env"
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error "https://$LAN_IP:8765/healthz" >/dev/null
python3 -B -I "$DEPLOYER" set-network --loopback
curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
listeners="$(ss -lnt | awk '$4 ~ /:8765$/ { print $4 }')"
[[ "$listeners" == "127.0.0.1:8765" ]]

create_dns_certificate() {
  local key="$WORK/pki/$1.key"
  local certificate="$WORK/pki/$1.crt"
  local ext="$WORK/pki/$1.ext"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$key"
  chmod 0600 "$key"
  printf '%s\n' \
    'basicConstraints=critical,CA:FALSE' \
    'keyUsage=critical,digitalSignature,keyEncipherment' \
    'extendedKeyUsage=serverAuth' \
    'subjectAltName=DNS:mcp-flow.miautrix.tech' > "$ext"
  openssl req -new -key "$key" -subj '/CN=mcp-flow.miautrix.tech' -out "$WORK/pki/$1.csr"
  openssl x509 -req -in "$WORK/pki/$1.csr" -CA "$WORK/pki/test-ca.crt" \
    -CAkey "$WORK/pki/test-ca.key" -CAcreateserial -days 3 -sha256 \
    -extfile "$ext" -out "$certificate"
  openssl x509 -in "$certificate" -noout -checkhost mcp-flow.miautrix.tech
}

create_intermediate() {
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
    -out "$WORK/pki/intermediate.key"
  chmod 0600 "$WORK/pki/intermediate.key"
  openssl req -new -key "$WORK/pki/intermediate.key" \
    -subj '/CN=Miautrix disposable intermediate' -out "$WORK/pki/intermediate.csr"
  printf '%s\n' 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    'keyUsage=critical,keyCertSign,cRLSign' > "$WORK/pki/intermediate.ext"
  openssl x509 -req -in "$WORK/pki/intermediate.csr" \
    -CA "$WORK/pki/test-ca.crt" -CAkey "$WORK/pki/test-ca.key" \
    -CAcreateserial -days 3 -sha256 -extfile "$WORK/pki/intermediate.ext" \
    -out "$WORK/pki/intermediate.crt"
}

create_dns_certificate public-direct
create_intermediate
create_dns_certificate_chain() {
  local key="$WORK/pki/$1.key"
  local leaf="$WORK/pki/$1-leaf.crt"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$key"
  chmod 0600 "$key"
  printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
    'keyUsage=critical,digitalSignature,keyEncipherment' \
    'extendedKeyUsage=serverAuth' \
    'subjectAltName=DNS:mcp-flow.miautrix.tech' > "$WORK/pki/$1.ext"
  openssl req -new -key "$key" -subj '/CN=mcp-flow.miautrix.tech' \
    -out "$WORK/pki/$1.csr"
  openssl x509 -req -in "$WORK/pki/$1.csr" \
    -CA "$WORK/pki/intermediate.crt" -CAkey "$WORK/pki/intermediate.key" \
    -CAcreateserial -days 3 -sha256 -extfile "$WORK/pki/$1.ext" -out "$leaf"
  cat "$leaf" "$WORK/pki/intermediate.crt" > "$WORK/pki/$1-chain.pem"
}
create_dns_certificate_chain public-chain
if ss -lntH | awk '$4 ~ /:80$/ { found=1 } END { exit !found }'; then
  echo "The disposable HTTP fixture port 80 is already in use." >&2
  exit 1
fi
cat > "$WORK/itflow-stub.py" <<'PY'
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

marker = Path(sys.argv[1])


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host", "").split(":", maxsplit=1)[0] != "flow.miautrix.tech":
            self.send_error(400)
            return
        marker.touch(exist_ok=True)
        time.sleep(1)
        body = json.dumps({"success": True, "data": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


ThreadingHTTPServer(("127.0.0.1", 80), Handler).serve_forever()
PY
python3 "$WORK/itflow-stub.py" "$WORK/itflow-request-started" \
  > "$WORK/itflow-stub.log" 2>&1 &
ITFLOW_STUB_PID=$!
for _ in {1..50}; do
  if curl --silent --max-time 1 http://127.0.0.1/api/v1/clients/read.php >/dev/null; then break; fi
  sleep 0.1
done
sed -i '/[[:space:]]mcp-flow\.miautrix\.tech\([[:space:]]\|$\)/d' /etc/hosts
printf '%s mcp-flow.miautrix.tech # temporary MCP deployment test\n' "$LAN_IP" >> /etc/hosts

# First prove a conventional leaf + intermediate chain; the server file excludes its root.
cat "$WORK/pki/public-chain-chain.pem" > "$WORK/pki/public-chain-fullchain.pem"
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-chain-fullchain.pem" \
  --key "$WORK/pki/public-chain.key"
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz >/dev/null
if curl --silent --output /dev/null --max-time 5 \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz; then
  echo "A client without the private root unexpectedly trusted the server." >&2
  exit 1
fi
# Then prove the actual Cloudflare shape: one leaf, directly signed by the root.
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"
[[ "$(grep -c -- '-----BEGIN CERTIFICATE-----' "$TLS_CURRENT/fullchain.pem")" == 1 ]]
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz >/dev/null
[[ "$(stat -c '%a:%U:%G' "$TLS_CURRENT/server-key.pem")" == "600:$SERVICE_USER:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%U:%G' "$TLS_CURRENT/fullchain.pem")" == "640:root:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%U:%G' "$ETC/tls")" == "750:root:$SERVICE_USER" ]]
tls_generation="$(readlink -f "$TLS_CURRENT")"
[[ "$(stat -c '%a:%U:%G' "$tls_generation")" == "750:root:$SERVICE_USER" ]]
stat -c '%a:%U:%G %n' /etc "$ETC" "$ETC/tls" "$tls_generation" \
  "$TLS_CURRENT/fullchain.pem" "$TLS_CURRENT/server-key.pem" | tee "$WORK/tls-permissions.log"
if runuser -u "$SERVICE_USER" -- test -w "$ETC"; then
  echo "Service account can write the TLS parent directory." >&2
  exit 1
fi
if runuser -u "$SERVICE_USER" -- test -w /etc; then
  echo "Service account can write /etc." >&2
  exit 1
fi
runuser -u "$SERVICE_USER" -- test -r "$TLS_CURRENT/server-key.pem"
if runuser -u "$SERVICE_USER" -- mv "$ETC/tls" "$ETC/tls-rename-probe" 2>"$WORK/tls-rename.stderr"; then
  echo "Service account renamed the TLS tree." >&2
  exit 1
fi
if runuser -u "$SERVICE_USER" -- rm "$TLS_CURRENT/server-key.pem" 2>"$WORK/tls-unlink.stderr"; then
  echo "Service account unlinked its TLS key." >&2
  exit 1
fi
if runuser -u "$SERVICE_USER" -- sh -c 'printf replacement > "$(dirname "$1")/.key-replacement-probe" && mv "$(dirname "$1")/.key-replacement-probe" "$1"' sh "$TLS_CURRENT/server-key.pem" 2>"$WORK/tls-replace.stderr"; then
  echo "Service account replaced its TLS key." >&2
  exit 1
fi
[[ -d "$ETC/tls" && -f "$TLS_CURRENT/server-key.pem" ]]
echo 'TLS write checks as service account: ETC=denied /etc=denied tls-rename=denied key-unlink=denied key-replacement=denied' \
  | tee "$WORK/tls-write-check.log"
grep -q '^MCP_ALLOWED_HOSTS=mcp-flow.miautrix.tech$' "$ETC/network.env"
runuser -u "$SERVICE_USER" -- test ! -r "$WORK/pki/test-ca.key"

create_dns_variant() {
  local name="$1" host="$2" validity="$3"
  local key="$WORK/pki/$name.key"
  local csr="$WORK/pki/$name.csr"
  local cert="$WORK/pki/$name.crt"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$key"
  chmod 0600 "$key"
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:%s\n' "$host" > "$WORK/pki/$name.ext"
  openssl req -new -key "$key" -subj "/CN=$host" -out "$csr"
  local validity_args=(-days "$validity")
  if ((validity < 0)); then
    validity_args=(-not_before "$(date -u -d '3 days ago' +%Y%m%d%H%M%SZ)"
      -not_after "$(date -u -d "$((-validity)) day ago" +%Y%m%d%H%M%SZ)")
  fi
  openssl x509 -req -in "$csr" -CA "$WORK/pki/test-ca.crt" \
    -CAkey "$WORK/pki/test-ca.key" -CAcreateserial "${validity_args[@]}" \
    -sha256 -extfile "$WORK/pki/$name.ext" -out "$cert"
}
create_dns_variant second-leaf mcp-flow.miautrix.tech 3
cat "$WORK/pki/public-direct.crt" "$WORK/pki/second-leaf.crt" \
  > "$WORK/pki/two-leaves.pem"
current_generation="$(readlink "$TLS_CURRENT")"
if python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/two-leaves.pem" \
  --key "$WORK/pki/public-direct.key"; then
  echo "A certificate bundle containing two leaf certificates was accepted." >&2
  exit 1
fi
[[ "$(readlink "$TLS_CURRENT")" == "$current_generation" ]]
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
echo "PASS two-leaf certificate bundle was rejected before changing the active generation"
create_dns_variant wrong-host other.invalid 3
if python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/wrong-host.crt" \
  --key "$WORK/pki/wrong-host.key"; then
  echo "A certificate for the wrong hostname was accepted." >&2
  exit 1
fi
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
if python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/wrong-host.key"; then
  echo "A mismatched certificate and private key were accepted." >&2
  exit 1
fi
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
create_dns_variant expired mcp-flow.miautrix.tech -1
if python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/expired.crt" \
  --key "$WORK/pki/expired.key"; then
  echo "An expired certificate was accepted." >&2
  exit 1
fi
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
create_dns_variant nearly-expired mcp-flow.miautrix.tech 1
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/nearly-expired.crt" \
  --key "$WORK/pki/nearly-expired.key"
python3 -B -I "$DEPLOYER" status | grep -q 'certificate warning=less than 30 days remain'
python3 -B -I "$DEPLOYER" check > "$WORK/near-expiry-check.log" 2>&1
grep -q 'Aviso: el certificado TLS vence' "$WORK/near-expiry-check.log"
python3 -B -I - "$WORK/pki/expired.crt" "$WORK/pki/expired.key" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "/opt/miautrix-itflow-mcp/current")
from mcp_deploy import System, prepare_tls_generation
system = System()
generation = prepare_tls_generation(system, Path(sys.argv[1]).read_bytes(), Path(sys.argv[2]).read_bytes())
system.replace_link(system.p.tls_current, generation)
PY
if python3 -B -I "$DEPLOYER" status > "$WORK/expired-status.log" 2>&1; then
  echo "status accepted an expired certificate." >&2
  exit 1
fi
grep -q 'certificate not-after=' "$WORK/expired-status.log"
grep -q 'certificate=expired' "$WORK/expired-status.log"
if grep -q 'health=healthy' "$WORK/expired-status.log"; then
  echo "status reported an expired TLS service healthy." >&2
  exit 1
fi
if python3 -B -I "$DEPLOYER" check > "$WORK/expired-check.log" 2>&1; then
  echo "check accepted an expired certificate." >&2
  exit 1
fi
grep -q 'El certificado TLS expiró' "$WORK/expired-check.log"
mkdir -m 0755 "$WORK/kill-systemctl-expired"
cat > "$WORK/kill-systemctl-expired/systemctl" <<'SH'
#!/bin/sh
if [ "${1:-}" = restart ]; then
  kill -KILL "$PPID" || true
  exit 137
fi
exec /usr/bin/systemctl "$@"
SH
chmod 0755 "$WORK/kill-systemctl-expired/systemctl"
if PATH="$WORK/kill-systemctl-expired:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
  python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"; then
  echo "The expired-pair TLS interruption unexpectedly returned normally." >&2
  exit 1
fi
[[ -f /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"
echo "PASS retry replaced an expired previous TLS generation with the supplied valid pair"
python3 -B -I "$DEPLOYER" check
echo "PASS hostname, key-match, expiration validation and status/check warnings"
create_dns_variant interrupted mcp-flow.miautrix.tech 3
mkdir -m 0755 "$WORK/kill-systemctl"
cat > "$WORK/kill-systemctl/systemctl" <<'SH'
#!/bin/sh
if [ "${1:-}" = restart ]; then
  kill -KILL "$PPID" || true
  exit 137
fi
exec /usr/bin/systemctl "$@"
SH
chmod 0755 "$WORK/kill-systemctl/systemctl"
if PATH="$WORK/kill-systemctl:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
  python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/interrupted.crt" \
  --key "$WORK/pki/interrupted.key"; then
  echo "The injected TLS interruption unexpectedly returned normally." >&2
  exit 1
fi
[[ -f /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/interrupted.crt" \
  --key "$WORK/pki/interrupted.key"
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz >/dev/null
echo "PASS interrupted public TLS configuration replayed from its durable record"

python3 -B -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server.crt \
  --key "$STATE/lan-server.key"
if PATH="$WORK/kill-systemctl:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
  python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"; then
  echo "The set-network TLS conversion interruption unexpectedly returned normally." >&2
  exit 1
fi
[[ -f /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
echo "PASS set-network TLS listener converted to public TLS on the retry"

# Simulate recovery stopping after the old generation has already been restored.
# The durable was_active intent must survive another interrupted retry, and an
# identical requested pair must still start and verify its listener.
systemctl stop miautrix-itflow-mcp.service
cp "$ETC/network.env" /var/lib/miautrix-itflow-mcp-deploy/tls-previous-network.env
python3 - "$TLS_CURRENT" /var/lib/miautrix-itflow-mcp-deploy/interrupted.json <<'PY'
import json, sys
from pathlib import Path
generation = Path(sys.argv[1]).resolve(strict=True).name
record = {
    "operation": "configure-public-tls",
    "desired": "public-tls",
    "previous": "public-tls",
    "was_active": True,
    "phase": "service-starting",
    "backup": {"previous_generation": generation},
}
Path(sys.argv[2]).write_text(json.dumps(record) + "\n")
Path("/etc/miautrix-itflow-mcp/operation-interrupted").write_text("interrupted\n")
PY
mkdir -m 0755 "$WORK/kill-systemctl-start"
cat > "$WORK/kill-systemctl-start/systemctl" <<'SH'
#!/bin/sh
if [ "${1:-}" = start ] && [ "${2:-}" = miautrix-itflow-mcp.service ]; then
  kill -KILL "$PPID" || true
  exit 137
fi
exec /usr/bin/systemctl "$@"
SH
chmod 0755 "$WORK/kill-systemctl-start/systemctl"
if PATH="$WORK/kill-systemctl-start:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
  python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"; then
  echo "The injected recovered-listener interruption unexpectedly returned normally." >&2
  exit 1
fi
[[ -f /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
python3 -B -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" --cert "$WORK/pki/public-direct.crt" \
  --key "$WORK/pki/public-direct.key"
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
curl --cacert "$WORK/pki/test-ca.crt" --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz | grep -q '"status":"ok"'
echo 'PASS idempotent TLS recovery retained start intent and verified the listener'

# H4: start is idempotent and the guard checks release/unit/schema on disk.
for attempt in {1..5}; do
  python3 -B -I "$DEPLOYER" start
  systemctl is-active --quiet miautrix-itflow-mcp.service
done
wait_public_health
echo 'PASS five repeated starts returned 0; the service stayed active and healthy'

systemctl stop miautrix-itflow-mcp.service
systemctl reset-failed miautrix-itflow-mcp.service
cat > /var/lib/miautrix-itflow-mcp-deploy/interrupted.json <<'JSON'
{"operation":"configure-public-tls","desired":"public-tls","previous":"public-tls","was_active":true,"phase":"prepared","backup":{"previous_generation":"gen-interrupted"}}
JSON
printf 'interrupted\n' > "$ETC/operation-interrupted"
chmod 0644 "$ETC/operation-interrupted"
systemctl start miautrix-itflow-mcp.service
systemctl is-active --quiet miautrix-itflow-mcp.service
wait_public_health
echo 'PASS interrupted TLS record did not block startup; listener health verified'
python3 -B -I "$DEPLOYER" clear-interrupted

assert_guard_denial() {
  local expected="$1" cursor state restarts result denials
  systemctl stop miautrix-itflow-mcp.service
  systemctl reset-failed miautrix-itflow-mcp.service
  cursor="$(journalctl -u miautrix-itflow-mcp.service -n 1 --show-cursor --no-pager \
    | sed -n 's/^-- cursor: //p')"
  systemctl start miautrix-itflow-mcp.service > "$WORK/guard-denial.log" 2>&1 || true
  state=activating
  for attempt in {1..20}; do
    state="$(systemctl show --property=ActiveState --value miautrix-itflow-mcp.service)"
    [[ "$state" == failed ]] && break
    sleep 0.1
  done
  restarts="$(systemctl show --property=NRestarts --value miautrix-itflow-mcp.service)"
  result="$(systemctl show --property=Result --value miautrix-itflow-mcp.service)"
  [[ "$state" == failed && "$restarts" == 0 && "$result" == exit-code ]]
  denials="$(journalctl -u miautrix-itflow-mcp.service --after-cursor="$cursor" --no-pager \
    | grep -Fc "$expected")"
  [[ "$denials" == 1 ]]
  echo "PASS guard denied once: ActiveState=$state NRestarts=$restarts Result=$result"
}

cp "$UNIT" "$WORK/unit.before-mismatch"
printf '\n# intentional disposable unit mismatch\n' >> "$UNIT"
systemctl daemon-reload
assert_guard_denial 'La unidad no coincide con la versión enlazada.'
cp "$WORK/unit.before-mismatch" "$UNIT"
systemctl daemon-reload

db_path="$STATE/operations.sqlite3"
db_version="$(python3 - "$db_path" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
version = db.execute('PRAGMA user_version').fetchone()[0]
if version < 1:
    raise SystemExit('test database has no applied schema')
db.execute(f'PRAGMA user_version={version - 1}')
db.commit()
print(version)
PY
)"
assert_guard_denial 'La base de datos está por detrás del esquema de la versión enlazada.'
python3 - "$db_path" "$db_version" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute(f'PRAGMA user_version={int(sys.argv[2])}')
db.commit()
PY
python3 -B -I "$DEPLOYER" start
systemctl is-active --quiet miautrix-itflow-mcp.service
public_health_ok=false
for attempt in {1..30}; do
  if curl --cacert "$WORK/pki/test-ca.crt" --fail --silent \
    --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
    https://mcp-flow.miautrix.tech:8765/healthz \
    | grep -q '"status":"ok"'; then
    public_health_ok=true
    break
  fi
  sleep 0.2
done
[[ "$public_health_ok" == true ]]
echo 'PASS version/unit mismatch and old schema each received one start denial'

listeners="$(ss -lnt | awk '$4 ~ /:8765$/ { print $4 }')"
if grep -Eq '^(0\\.0\\.0\\.0|\\*|\\[::\\]):8765$' <<< "$listeners"; then
  echo "The D-21 listener must not bind to a wildcard address." >&2
  exit 1
fi
curl --cacert "$WORK/pki/test-ca.crt" --silent --output /dev/null --write-out '%{http_code}' \
  --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" --request POST \
  --header 'Content-Type: application/json' --header 'Accept: application/json, text/event-stream' \
  --data '{}' https://mcp-flow.miautrix.tech:8765/mcp | grep -q '^401$'
if [[ -n "$BAD_SOURCE" ]]; then
  disallowed="$(curl --cacert "$WORK/pki/test-ca.crt" --interface "$BAD_SOURCE" \
    --silent --output /dev/null --write-out '%{http_code}' \
    --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" --request POST \
    --header 'Content-Type: application/json' \
    --header 'Accept: application/json, text/event-stream' --data '{}' \
    --header 'Authorization: Bearer test-only-token' \
    https://mcp-flow.miautrix.tech:8765/mcp)"
  [[ "$disallowed" == 403 ]]
fi
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -B -I "$DEPLOYER" status | grep -q 'service=active'
echo "PASS Origin TLS install: intermediate chain and single direct-root leaf; trusted client succeeds, untrusted client fails"

python3 -B -I "$DEPLOYER" set-network --loopback
curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
echo "PASS LAN TLS, allowed source, missing token, rejected source, DNS/SNI health and loopback restore"

{
  find "$FIXTURE" -printf '%y %m %u:%g %p\n'
  find "$FIXTURE" -type f -exec sha256sum {} +
} | sort > "$WORK/itflow.after"
diff -u "$fixture_before" "$WORK/itflow.after"
[[ "$(systemctl show --property=MainPID --value mariadb.service)" == "$restarted_mariadb_pid" ]]
[[ "$(awk '{print $22}' "/proc/$restarted_mariadb_pid/stat")" == "$restarted_mariadb_start" ]]
echo "PASS ITFlow fixture files unchanged; MariaDB remained running after explicit restart"
if python3 -B -I "$DEPLOYER" uninstall > "$WORK/unconfirmed-uninstall.log" 2>&1; then
  echo "Uninstall without --yes unexpectedly succeeded." >&2
  exit 1
fi
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/interrupted.json ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
echo "PASS unconfirmed uninstall left the active deployment and interruption state unchanged"
python3 -B -I - "$DEPLOYER" <<'PY'
import importlib.util
import sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("mcp_deploy_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = module
spec.loader.exec_module(module)
system = module.System()
target = system.p.deploy / "tls-previous-key.pem"
target.write_bytes(b"obviously-fake-key-copy")
original_secure_remove = system.secure_remove_key
def injected_secure_remove(path):
    if path == target:
        raise PermissionError("injected unlink failure")
    original_secure_remove(path)
system.secure_remove_key = injected_secure_remove
try:
    module.uninstall(system, True)
except PermissionError:
    pass
else:
    raise SystemExit("uninstall ignored an injected TLS unlink failure")
assert system.user_exists(), "uninstall deleted the service identity after the unlink failure"
assert target.is_file(), "the injected recovery key copy unexpectedly disappeared"
PY
echo "PASS uninstall failed loudly and retained the account after an injected TLS unlink failure"
python3 -B -I "$DEPLOYER" uninstall --yes
[[ ! -e "$BASE" && ! -e "$UNIT" ]]
[[ -f "$ETC/server.env" && -f "$STATE/operations.sqlite3" && -d "$STATE/backups" ]]
[[ ! -e "$TLS_CURRENT" && ! -e "$ETC/tls" && ! -e "$STATE/tls" ]]
[[ ! -e /var/lib/miautrix-itflow-mcp-deploy/tls-previous-key.pem ]]
echo "PASS uninstall stopped and removed the service while preserving configuration and backups"
rm -rf -- "$ETC" "$STATE" /var/lib/miautrix-itflow-mcp-deploy /usr/local/lib/miautrix-itflow-mcp
if getent passwd "$SERVICE_USER" >/dev/null; then
  userdel "$SERVICE_USER"
fi
systemctl daemon-reload
echo "Live systemd deployment and failure-recovery scenarios passed."
