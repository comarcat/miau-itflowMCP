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
UNIT=/etc/systemd/system/miautrix-itflow-mcp.service
FIXTURE=/var/www/itflow
SOCKET_DIR=/run/mysqld
WORK="$(mktemp -d /root/mcp-deploy-live.XXXXXX)"
BAD_SOURCE=""
ITFLOW_STUB_PID=""
CF_CREDENTIALS=/root/.secrets/cloudflare.ini
CERTBOT_LINEAGE=/etc/letsencrypt/live/mcp-flow.miautrix.tech
RENEW_HOOK=/etc/letsencrypt/renewal-hooks/deploy/miautrix-itflow-mcp.sh
cp /etc/hosts "$WORK/hosts.before"
cleanup() {
  if [[ -n "$ITFLOW_STUB_PID" ]]; then
    kill "$ITFLOW_STUB_PID" 2>/dev/null || true
    wait "$ITFLOW_STUB_PID" 2>/dev/null || true
  fi
  if [[ -f "$WORK/hosts.before" ]]; then
    cat "$WORK/hosts.before" > /etc/hosts
  fi
  rm -f -- "$CF_CREDENTIALS" "$CERTBOT_LINEAGE/fullchain.pem" \
    "$CERTBOT_LINEAGE/privkey.pem" "$RENEW_HOOK"
  if [[ -n "$BAD_SOURCE" ]]; then
    ip address del "$BAD_SOURCE/32" dev lo 2>/dev/null || true
  fi
  if [[ -f /usr/local/share/ca-certificates/mcp-deploy-live-test.crt ]]; then
    rm -f -- /usr/local/share/ca-certificates/mcp-deploy-live-test.crt
    update-ca-certificates --fresh >/dev/null 2>&1 || true
  fi
  rm -rf -- "$WORK"
}
trap cleanup EXIT

[[ ! -e "$BASE" && ! -e "$ETC" && ! -e "$UNIT" ]] || {
  echo "Refusing: clean the previous test deployment before starting." >&2
  exit 2
}
[[ ! -e "$CF_CREDENTIALS" && ! -e "$CERTBOT_LINEAGE" && ! -e "$RENEW_HOOK" ]] || {
  echo "Refusing: the disposable certificate test paths are already present." >&2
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
python3 -I "$DEPLOYER" preflight
echo "PASS preflight"

python3 -I "$DEPLOYER" install --bundle "$BUNDLE"
current_before="$(readlink "$BASE/current")"
[[ -f "$BASE/current/mcp_deploy.py" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/mcp_deploy.py")" == "644:root" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/unit.service")" == "644:root" ]]
[[ "$(stat -c '%a:%U' "$BASE/current/check-isolation.py")" == "755:root" ]]
unit_before="$(sha256sum "$UNIT" | cut -d ' ' -f 1)"
python3 -I "$DEPLOYER" install --bundle "$BUNDLE"
[[ "$(readlink "$BASE/current")" == "$current_before" ]]
[[ "$(sha256sum "$UNIT" | cut -d ' ' -f 1)" == "$unit_before" ]]
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "The service should still be stopped after install." >&2
  exit 1
fi
echo "PASS fresh install and idempotent re-run; service remained stopped"
if python3 -I "$DEPLOYER" rollback; then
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
if python3 -I "$DEPLOYER" check; then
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
python3 -I "$DEPLOYER" check
echo "PASS service-user check rejects invalid configuration and accepts valid configuration"

python3 -I "$DEPLOYER" start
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
python3 -I "$DEPLOYER" status | tee "$WORK/status"
grep -q 'isolation=verified' "$WORK/status"
systemctl restart mariadb.service
systemctl is-active --quiet mariadb.service
restarted_mariadb_pid="$(systemctl show --property=MainPID --value mariadb.service)"
restarted_mariadb_start="$(awk '{print $22}' "/proc/$restarted_mariadb_pid/stat")"
[[ "$restarted_mariadb_pid" != "$mariadb_pid_before" || "$restarted_mariadb_start" != "$mariadb_start_before" ]]
systemctl restart miautrix-itflow-mcp.service
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -I "$DEPLOYER" status | grep -q 'isolation=verified'
echo "PASS isolation of config.php, uploads and MariaDB sockets across MariaDB restart"

cp -a "$BUNDLE" "$WORK/bundle-v2"
printf 'variant=healthy-upgrade\n' >> "$WORK/bundle-v2/TARGET"
(cd "$WORK/bundle-v2" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -I "$DEPLOYER" upgrade --bundle "$WORK/bundle-v2"
current_after_upgrade="$(readlink "$BASE/current")"
[[ "$current_after_upgrade" != "$current_before" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
systemctl show --property=ExecStart --property=FragmentPath miautrix-itflow-mcp.service
python3 -I "$DEPLOYER" check
echo "PASS healthy upgrade activated a distinct release"

python3 -I "$DEPLOYER" rollback
[[ "$(readlink "$BASE/current")" == "$current_before" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -I "$DEPLOYER" check
echo "PASS same-schema rollback restored the previous release"

cp -a "$BUNDLE" "$WORK/bundle-stopped-upgrade"
printf 'variant=stopped-upgrade\n' >> "$WORK/bundle-stopped-upgrade/TARGET"
(cd "$WORK/bundle-stopped-upgrade" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
systemctl stop miautrix-itflow-mcp.service
python3 -I "$DEPLOYER" upgrade --bundle "$WORK/bundle-stopped-upgrade"
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "An upgrade started a service that was stopped before the upgrade." >&2
  exit 1
fi
echo "PASS upgrade preserved the stopped service state"
python3 -I "$DEPLOYER" start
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
    python3 -I "$SCRIPT_DIR/assert-stopped-backup.py" "$DEPLOYER" "$WORK/$variant"
  elif python3 -I "$DEPLOYER" upgrade --bundle "$WORK/$variant"; then
    echo "The $variant test bundle unexpectedly upgraded." >&2
    exit 1
  fi
  [[ "$(readlink "$BASE/current")" == "$previous" ]]
  systemctl is-active --quiet miautrix-itflow-mcp.service
  curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
  python3 -I "$DEPLOYER" check
  [[ "$(database_schema)" == "$old_schema" ]]
  echo "PASS failed $variant upgrade restored code, database and active service"
  python3 -I "$DEPLOYER" clear-interrupted
}

current_stable="$(readlink "$BASE/current")"
schema_stable="$(database_schema)"
for variant in crash health-fail migration-fail; do
  python3 -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/$variant" "$variant"
  (cd "$WORK/$variant" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
  check_failed_upgrade_recovery "$variant" "$current_stable" "$schema_stable"
done

python3 -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/migration-success" migration-success
(cd "$WORK/migration-success" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -I "$DEPLOYER" upgrade --bundle "$WORK/migration-success"
[[ "$(database_schema)" != "$schema_stable" ]]
if python3 -I "$DEPLOYER" rollback; then
  echo "A schema-changing rollback unexpectedly proceeded without --yes." >&2
  exit 1
fi
python3 -I "$DEPLOYER" clear-interrupted
python3 -I "$DEPLOYER" rollback --yes
[[ "$(readlink "$BASE/current")" == "$current_stable" ]]
[[ "$(database_schema)" == "$schema_stable" ]]
systemctl is-active --quiet miautrix-itflow-mcp.service
python3 -I "$DEPLOYER" check
echo "PASS schema-changing rollback restored its database backup after explicit confirmation"

python3 -I "$SCRIPT_DIR/make-variant.py" "$BUNDLE" "$WORK/start-health-fail" health-fail
(cd "$WORK/start-health-fail" && sha256sum -- *.whl requirements.txt TARGET mcp_deploy.py database_helper.py check-isolation.py unit.service server.env.example wheelhouse/*.whl > SHA256SUMS)
python3 -I "$DEPLOYER" install --bundle "$WORK/start-health-fail"
good_current="$(readlink "$BASE/current")"
bad_digest="$(sha256sum "$WORK/start-health-fail/SHA256SUMS" | cut -d ' ' -f 1)"
systemctl stop miautrix-itflow-mcp.service
ln -sfn "$BASE/releases/release-${bad_digest:0:16}" "$BASE/current"
if python3 -I "$DEPLOYER" start; then
  echo "A service that returned HTTP 503 unexpectedly passed start." >&2
  exit 1
fi
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "A failed start left the HTTP 503 process active." >&2
  exit 1
fi
ln -sfn "$good_current" "$BASE/current"
python3 -I "$DEPLOYER" start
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
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "extendedKeyUsage=serverAuth" \
  -addext "subjectAltName=URI:urn:miautrix:disposable-test-ca" \
  -out "$WORK/pki/test-ca.crt"
install -d -o root -g root -m 0755 /usr/local/share/miautrix-itflow-mcp-test
install -m 0644 "$WORK/pki/test-ca.crt" /usr/local/share/ca-certificates/mcp-deploy-live-test.crt
update-ca-certificates >/dev/null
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
python3 -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server.crt \
  --key "$STATE/lan-server.key"
curl --fail --silent --show-error "https://$LAN_IP:8765/healthz" >/dev/null
unauthorized="$(curl --silent --output /dev/null --write-out '%{http_code}' \
  --request POST --header 'Content-Type: application/json' \
  --header 'Accept: application/json, text/event-stream' --data '{}' \
  "https://$LAN_IP:8765/mcp")"
[[ "$unauthorized" == 401 ]]
disallowed="$(curl --interface "$BAD_SOURCE" --silent --output /dev/null \
  --write-out '%{http_code}' --request POST --header 'Content-Type: application/json' \
  --header 'Accept: application/json, text/event-stream' --data '{}' \
  "https://$LAN_IP:8765/mcp")"
[[ "$disallowed" == 403 ]]
listeners="$(ss -lnt | awk '$4 ~ /:8765$/ { print $4 }')"
if grep -Eq '^(0\.0\.0\.0|\*|\[::\]):8765$' <<< "$listeners"; then
  echo "The MCP port must not bind to a wildcard address." >&2
  exit 1
fi
create_server_certificate "$STATE/lan-server-renewed.key" \
  /usr/local/share/miautrix-itflow-mcp-test/server-renewed.crt "$LAN_IP"
python3 -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server-renewed.crt \
  --key "$STATE/lan-server-renewed.key"
curl --fail --silent --show-error "https://$LAN_IP:8765/healthz" >/dev/null
create_server_certificate "$STATE/lan-server-wrong.key" \
  /usr/local/share/miautrix-itflow-mcp-test/server-wrong.crt 10.99.0.1
if python3 -I "$DEPLOYER" set-network --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES" \
  --cert /usr/local/share/miautrix-itflow-mcp-test/server-wrong.crt \
  --key "$STATE/lan-server-wrong.key"; then
  echo "A server certificate with the wrong IP SAN was accepted." >&2
  exit 1
fi
grep -q "MCP_BIND=$LAN_IP" "$ETC/network.env"
curl --fail --silent --show-error "https://$LAN_IP:8765/healthz" >/dev/null
python3 -I "$DEPLOYER" set-network --loopback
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

create_dns_certificate public-server
create_dns_certificate public-server-renewed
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

install -d -m 0700 /root/.secrets
printf '%s\n' 'dns_cloudflare_api_token = fake-test-token-not-a-real-secret' > "$CF_CREDENTIALS"
chmod 0600 "$CF_CREDENTIALS"
mkdir -m 0755 "$WORK/fake-bin"
cat > "$WORK/fake-bin/certbot" <<EOF
#!/bin/sh
set -eu
case "\${1:-}" in
  plugins)
    printf '%s\n' 'dns-cloudflare'
    ;;
  certonly)
    install -d -o root -g root -m 0755 '$CERTBOT_LINEAGE'
    install -o root -g root -m 0644 '$WORK/pki/public-server.crt' '$CERTBOT_LINEAGE/fullchain.pem'
    install -o root -g root -m 0600 '$WORK/pki/public-server.key' '$CERTBOT_LINEAGE/privkey.pem'
    ;;
  renew)
    install -o root -g root -m 0644 '$WORK/pki/public-server-renewed.crt' '$CERTBOT_LINEAGE/fullchain.pem'
    install -o root -g root -m 0600 '$WORK/pki/public-server-renewed.key' '$CERTBOT_LINEAGE/privkey.pem'
    RENEWED_LINEAGE='$CERTBOT_LINEAGE' '$RENEW_HOOK'
    ;;
  *)
    exit 2
    ;;
esac
EOF
chmod 0755 "$WORK/fake-bin/certbot"
export PATH="$WORK/fake-bin:$PATH"
python3 -I "$DEPLOYER" configure-public-tls --bind "$LAN_IP" \
  --allowed-sources "$ALLOWED_SOURCES"
curl --fail --silent --show-error --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz >/dev/null
[[ "$(stat -c '%a:%U' "$STATE/mcp-server-key.pem")" == "600:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%G' "$ETC/mcp-fullchain.pem")" == "640:$SERVICE_USER" ]]
[[ "$(stat -c '%a:%U' "$CF_CREDENTIALS")" == "600:root" ]]
grep -q '^MCP_ALLOWED_HOSTS=mcp-flow.miautrix.tech$' "$ETC/network.env"
runuser -u "$SERVICE_USER" -- test ! -r "$WORK/pki/test-ca.key"
runuser -u "$SERVICE_USER" -- test ! -r "$CF_CREDENTIALS"
listeners="$(ss -lnt | awk '$4 ~ /:8765$/ { print $4 }')"
if grep -Eq '^(0\.0\.0\.0|\*|\[::\]):8765$' <<< "$listeners"; then
  echo "The D-21 listener must not bind to a wildcard address." >&2
  exit 1
fi
curl --silent --output /dev/null --write-out '%{http_code}' --resolve \
  "mcp-flow.miautrix.tech:8765:$LAN_IP" --request POST \
  --header 'Content-Type: application/json' --header 'Accept: application/json, text/event-stream' \
  --data '{}' https://mcp-flow.miautrix.tech:8765/mcp | grep -q '^401$'
if [[ -n "$BAD_SOURCE" ]]; then
  disallowed="$(curl --interface "$BAD_SOURCE" --silent --output /dev/null \
    --write-out '%{http_code}' --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
    --request POST --header 'Content-Type: application/json' \
    --header 'Accept: application/json, text/event-stream' --data '{}' \
    --header 'Authorization: Bearer test-only-token' \
    https://mcp-flow.miautrix.tech:8765/mcp)"
  [[ "$disallowed" == 403 ]]
fi

systemctl stop miautrix-itflow-mcp.service
runuser -u "$SERVICE_USER" -- chmod 000 "$STATE/mcp-server-key.pem"
if python3 -I "$DEPLOYER" start; then
  echo "The service started with an unreadable TLS key." >&2
  exit 1
fi
if systemctl is-active --quiet miautrix-itflow-mcp.service; then
  echo "The listener started despite an unreadable TLS key." >&2
  exit 1
fi
python3 -I "$DEPLOYER" status | grep -q 'interrupted=no'
runuser -u "$SERVICE_USER" -- chmod 0600 "$STATE/mcp-server-key.pem"
python3 -I "$DEPLOYER" start
systemctl is-active --quiet miautrix-itflow-mcp.service

cat > "$WORK/inflight-client.py" <<'PY'
import asyncio
import ssl
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    client = httpx2.AsyncClient(
        headers={"Authorization": "Bearer test-only-token"},
        verify=ssl.create_default_context(cafile="/etc/ssl/certs/ca-certificates.crt"),
    )
    async with streamable_http_client(
        "https://mcp-flow.miautrix.tech:8765/mcp", http_client=client
    ) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool("itflow_health", {})
            if result.is_error:
                raise RuntimeError("itflow_health request failed")
            print("INFLIGHT_DONE", flush=True)


asyncio.run(main())
PY
"$BASE/current/venv/bin/python" -I "$WORK/inflight-client.py" \
  > "$WORK/inflight.log" 2>&1 &
CLIENT_PID=$!
for _ in {1..100}; do
  [[ -e "$WORK/itflow-request-started" ]] && break
  if ! kill -0 "$CLIENT_PID" 2>/dev/null; then
    cat "$WORK/inflight.log" >&2
    echo "The in-flight MCP read ended before reaching the ITFlow fixture." >&2
    exit 1
  fi
  sleep 0.1
done
[[ -e "$WORK/itflow-request-started" ]]
certbot renew
if ! wait "$CLIENT_PID"; then
  cat "$WORK/inflight.log" >&2
  echo "The in-flight MCP read did not finish across certificate renewal." >&2
  exit 1
fi
grep -q '^INFLIGHT_DONE$' "$WORK/inflight.log"
systemctl is-active --quiet miautrix-itflow-mcp.service
curl --fail --silent --show-error --resolve "mcp-flow.miautrix.tech:8765:$LAN_IP" \
  https://mcp-flow.miautrix.tech:8765/healthz >/dev/null
python3 -I "$DEPLOYER" status | grep -q 'service=active'
echo "PASS DNS-01 certificate install and renewal preserved an in-flight read across restart"
python3 -I "$DEPLOYER" set-network --loopback
curl --fail --silent --show-error http://127.0.0.1:8765/healthz >/dev/null
rm -f -- /usr/local/share/ca-certificates/mcp-deploy-live-test.crt
update-ca-certificates --fresh >/dev/null
echo "PASS LAN TLS, allowed source, missing token, rejected source, DNS/SNI health and loopback restore"

{
  find "$FIXTURE" -printf '%y %m %u:%g %p\n'
  find "$FIXTURE" -type f -exec sha256sum {} +
} | sort > "$WORK/itflow.after"
diff -u "$fixture_before" "$WORK/itflow.after"
[[ "$(systemctl show --property=MainPID --value mariadb.service)" == "$restarted_mariadb_pid" ]]
[[ "$(awk '{print $22}' "/proc/$restarted_mariadb_pid/stat")" == "$restarted_mariadb_start" ]]
echo "PASS ITFlow fixture files unchanged; MariaDB remained running after explicit restart"
python3 -I "$DEPLOYER" uninstall --yes
[[ ! -e "$BASE" && ! -e "$UNIT" ]]
[[ -f "$ETC/server.env" && -f "$STATE/operations.sqlite3" && -d "$STATE/backups" ]]
echo "PASS uninstall stopped and removed the service while preserving configuration and backups"
rm -rf -- "$ETC" "$STATE" /var/lib/miautrix-itflow-mcp-deploy /usr/local/lib/miautrix-itflow-mcp
if getent passwd "$SERVICE_USER" >/dev/null; then
  userdel "$SERVICE_USER"
fi
systemctl daemon-reload
echo "Live systemd deployment and failure-recovery scenarios passed."
