#!/usr/bin/env bash
set -euo pipefail

[[ "$(hostname)" == "miau-itflow-test" && "$(id -u)" == "0" ]] || {
  echo "Refusing: C1 live validation is limited to root in miau-itflow-test." >&2
  exit 2
}

BUNDLE="${1:?usage: round10-c1-rollback.sh BUNDLE_DEPLOY_DIRECTORY}"
DEPLOYER="$BUNDLE/mcp_deploy.py"
ETC=/etc/miautrix-itflow-mcp
SERVICE=miautrix-itflow-mcp.service
IP="$(ip -4 -o addr show dev eth0 scope global | awk '{print $4; exit}')"
IP="${IP%/*}"
WORK=/root/r10/c1
mkdir -m 0700 -p "$WORK"

unit_pid="$(systemctl show --property=MainPID --value "$SERVICE")"
listener="$(ss -H -ltnp | awk '$4 ~ /:8765$/ {print}')"
grep -F "pid=$unit_pid," <<< "$listener" >/dev/null || {
  echo "The port 8765 listener is not the test unit's process." >&2
  exit 2
}

local_fingerprint="$(openssl x509 -in "$ETC/tls/current/fullchain.pem" -noout -fingerprint -sha256)"
served_fingerprint="$(timeout 3 openssl s_client -connect "$IP:8765" \
  -servername mcp-flow.miautrix.tech </dev/null 2>/dev/null |
  openssl x509 -noout -fingerprint -sha256)"
[[ "$local_fingerprint" == "$served_fingerprint" ]] || {
  echo "Served certificate differs from the generation installed by the test unit." >&2
  exit 2
}

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$WORK/server.key" 2>/dev/null
chmod 0600 "$WORK/server.key"
printf '%s\n' \
  'basicConstraints=critical,CA:FALSE' \
  'keyUsage=critical,digitalSignature,keyEncipherment' \
  'extendedKeyUsage=serverAuth' \
  "subjectAltName=DNS:mcp-flow.miautrix.tech,IP:$IP" > "$WORK/server.ext"
openssl req -new -key "$WORK/server.key" -subj '/CN=mcp-flow.miautrix.tech' \
  -out "$WORK/server.csr"
openssl x509 -req -in "$WORK/server.csr" -CA /root/r10/tls/ca.crt \
  -CAkey /root/r10/tls/ca.key -CAcreateserial -days 3 -sha256 \
  -extfile "$WORK/server.ext" -out "$WORK/server.crt" >/dev/null 2>&1

set +e
python3 -B -I - "$DEPLOYER" "$IP" "$WORK/server.crt" "$WORK/server.key" \
  >"$WORK/python.stdout" 2>"$WORK/python.stderr" <<'PY'
import hashlib
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("r10_mcp_deploy", sys.argv[1])
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

system = module.System()
link = system.p.tls_current
previous = link.resolve(strict=True)
previous_cert_hash = hashlib.sha256((previous / "fullchain.pem").read_bytes()).hexdigest()
previous_key_hash = hashlib.sha256((previous / "server-key.pem").read_bytes()).hexdigest()
generations_before = {path.name for path in system.p.tls_root.iterdir() if path.is_dir()}
health = module.System.health
checks = 0

def fail_first_after_real_probe(self, env_file=None):
    global checks
    health(self, env_file)
    checks += 1
    if checks == 1:
        raise module.DeployError("injected first verification failure after healthy probe")

module.System.health = fail_first_after_real_probe
command_status = module.main(
    [
        "configure-public-tls",
        "--bind",
        sys.argv[2],
        "--allowed-sources",
        "172.20.0.0/20",
        "--cert",
        sys.argv[3],
        "--key",
        sys.argv[4],
    ]
)
assert command_status != 0, "configure-public-tls unexpectedly returned 0"
assert checks == 2, f"expected failing first verification plus successful recovery, got {checks}"
restored = link.resolve(strict=True)
assert (restored / "fullchain.pem").is_file() and (restored / "server-key.pem").is_file()
assert hashlib.sha256((restored / "fullchain.pem").read_bytes()).hexdigest() == previous_cert_hash
assert hashlib.sha256((restored / "server-key.pem").read_bytes()).hexdigest() == previous_key_hash
generations_after = {path.name for path in system.p.tls_root.iterdir() if path.is_dir()}
assert generations_after <= generations_before | {restored.name}, "failed new generation was retained"
assert restored.name not in generations_before, "rollback target should be a restored generation copy"
if __import__("os").environ.get("R12_INJECT_ASSERTION_FAILURE") == "1":
    raise AssertionError("injected harness assertion failure")
print("C1 configure-public-tls propagated the first post-probe failure; previous TLS pair restored")
raise SystemExit(command_status)
PY
command_status=$?
set -e
[[ "$command_status" -ne 0 ]] || {
  echo "The injected configure-public-tls command unexpectedly returned 0." >&2
  exit 1
}
[[ "$command_status" -eq 1 ]] || {
  echo "The injected configure-public-tls failure returned unexpected status $command_status (expected 1)." >&2
  exit 1
}
grep -F "injected first verification failure after healthy probe" "$WORK/python.stderr" >/dev/null || {
  echo "The expected injected verification failure was not reported by the deployer." >&2
  exit 1
}
grep -F "C1 configure-public-tls propagated the first post-probe failure; previous TLS pair restored" \
  "$WORK/python.stdout" >/dev/null || {
    echo "The Python verification assertions did not all complete successfully." >&2
    exit 1
  }
echo "C1 configure-public-tls command exit=$command_status (expected nonzero)"

systemctl restart "$SERVICE"
listener=""
for attempt in {1..50}; do
  unit_pid="$(systemctl show --property=MainPID --value "$SERVICE")"
  listener="$(ss -H -ltnp | awk '$4 ~ /:8765$/ {print}')"
  if systemctl is-active --quiet "$SERVICE" && grep -F "pid=$unit_pid," <<< "$listener" >/dev/null; then
    break
  fi
  sleep 0.1
done
grep -F "pid=$unit_pid," <<< "$listener" >/dev/null || {
  echo "After the real unit restart, port 8765 is not served by the test unit." >&2
  exit 1
}
local_fingerprint="$(openssl x509 -in "$ETC/tls/current/fullchain.pem" -noout -fingerprint -sha256)"
served_fingerprint="$(timeout 3 openssl s_client -connect "$IP:8765" \
  -servername mcp-flow.miautrix.tech </dev/null 2>/dev/null |
  openssl x509 -noout -fingerprint -sha256)"
[[ "$local_fingerprint" == "$served_fingerprint" ]]
curl --cacert /root/r10/tls/ca.crt --fail --silent --show-error \
  --resolve "mcp-flow.miautrix.tech:8765:$IP" \
  https://mcp-flow.miautrix.tech:8765/healthz
echo "C1 real systemd restart passed with the restored certificate and healthy HTTPS listener"
