#!/usr/bin/env bash
# Shared deployment settings, health, activation and transaction handling.

deploy_die() { printf 'deployment: %s\n' "$*" >&2; return 1; }
valid_release_name() { [[ ${1:-} =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; }
resolve_release() {
  local name=$1 resolved
  valid_release_name "$name" || deploy_die "unsafe release name: $name" || return
  resolved=$(realpath -e "$BASE/releases/$name") || return
  [[ $resolved == "$BASE"/releases/* && -d $resolved ]] || deploy_die 'release escapes releases directory'
  printf '%s\n' "$resolved"
}
load_unit_settings() {
  local file key value
  MCP_BIND=127.0.0.1 MCP_PORT=8765 MCP_ALLOWED_SOURCES= MCP_TLS_CERT_FILE= MCP_TLS_KEY_FILE= MCP_ALLOWED_HOSTS=
  for file in "$ETC/server.env" "$ETC/deploy.env"; do
    [[ -f $file ]] || continue
    while IFS= read -r line || [[ -n $line ]]; do
      [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
      [[ $line == *=* ]] || deploy_die "invalid environment line in $file" || return
      key=${line%%=*}; value=${line#*=}
      case $key in MCP_BIND|MCP_PORT|MCP_ALLOWED_SOURCES|MCP_TLS_CERT_FILE|MCP_TLS_KEY_FILE|MCP_ALLOWED_HOSTS) ;;
        *) continue;;
      esac
      [[ $value != *[\'\"\`\$]* ]] || deploy_die "unsupported shell syntax in $file" || return
      printf -v "$key" '%s' "$value"
    done < "$file"
  done
  if [[ -n $MCP_TLS_CERT_FILE && -n $MCP_TLS_KEY_FILE ]]; then
    HEALTH_SCHEME=https; HEALTH_CA=(--cacert "$ETC/client-ca.pem")
  elif [[ -z $MCP_TLS_CERT_FILE && -z $MCP_TLS_KEY_FILE ]]; then
    HEALTH_SCHEME=http; HEALTH_CA=()
  else deploy_die 'TLS certificate and key must be configured together'; return 1
  fi
  if [[ $MCP_BIND == *:* ]]; then HEALTH_HOST="[$MCP_BIND]"; else HEALTH_HOST=$MCP_BIND; fi
  HEALTH_URL="$HEALTH_SCHEME://$HEALTH_HOST:$MCP_PORT/healthz"
}
health_check() {
  local i
  for ((i=0; i<30; i++)); do
    systemctl is-active --quiet "$UNIT" || { sleep 1; continue; }
    if curl --fail --silent --max-time 2 "${HEALTH_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1; then
      sleep 2
      systemctl is-active --quiet "$UNIT" && curl --fail --silent --max-time 2 "${HEALTH_CA[@]}" "$HEALTH_URL" >/dev/null 2>&1 && return 0
    fi
    sleep 1
  done
  deploy_die 'service did not remain active and answer /healthz within 30 seconds'
}
activate_release() {
  local path=$1 tmp="$BASE/.current.$$.next"
  [[ $path == "$BASE"/releases/* && -d $path ]] || deploy_die 'invalid release path' || return
  rm -f -- "$tmp"
  ln -s -- "$path" "$tmp"
  mv -Tf -- "$tmp" "$BASE/current"
}
restore_release() {
  local path=${1:-}
  if [[ -n $path && -d $path ]]; then activate_release "$path"
  else rm -f -- "$BASE/current" "$BASE/.current.$$.next"; fi
}

TX_ACTIVE=0
TX_META=
TX_OLD_RELEASE=
TX_WAS_ACTIVE=0
TX_TMP=
transaction_restore() {
  local status=${1:-1}
  (( TX_ACTIVE )) || return "$status"
  trap - EXIT ERR INT TERM
  set +e
  systemctl stop "$UNIT" >/dev/null 2>&1
  restore_release "$TX_OLD_RELEASE"
  [[ -e $TX_META/unit ]] && cp -a -- "$TX_META/unit" "$UNIT_FILE" || [[ ! -e $TX_UNIT_PRESENT ]] && rm -f -- "$UNIT_FILE"
  [[ -e $TX_META/dropin ]] && cp -a -- "$TX_META/dropin" "$DROPIN" || true
  [[ -e $TX_META/env ]] && cp -a -- "$TX_META/env" "$ETC/deploy.env" || [[ ! -e $TX_ENV_PRESENT ]] && rm -f -- "$ETC/deploy.env"
  systemctl daemon-reload >/dev/null 2>&1
  if (( TX_WAS_ACTIVE )); then systemctl start "$UNIT" >/dev/null 2>&1; else systemctl stop "$UNIT" >/dev/null 2>&1; fi
  TX_ACTIVE=0
  return "$status"
}
transaction_begin() {
  install -d -o root -g root -m 0700 "$META_DIR/transactions"
  TX_META="$META_DIR/transactions/$(date +%s)-$$"
  install -d -o root -g root -m 0700 "$TX_META"
  TX_OLD_RELEASE=$(realpath -e "$BASE/current" 2>/dev/null || true)
  [[ -e $UNIT_FILE ]] && TX_UNIT_PRESENT=1 || TX_UNIT_PRESENT=
  [[ -e $ETC/deploy.env ]] && TX_ENV_PRESENT=1 || TX_ENV_PRESENT=
  [[ -f $UNIT_FILE ]] && cp -a -- "$UNIT_FILE" "$TX_META/unit"
  [[ -f $DROPIN ]] && cp -a -- "$DROPIN" "$TX_META/dropin"
  [[ -f $ETC/deploy.env ]] && cp -a -- "$ETC/deploy.env" "$TX_META/env"
  systemctl is-active --quiet "$UNIT" && TX_WAS_ACTIVE=1 || TX_WAS_ACTIVE=0
  TX_ACTIVE=1
  trap 'transaction_restore $?' EXIT
  trap 'transaction_restore 130; exit 130' INT
  trap 'transaction_restore 143; exit 143' TERM
  trap 'transaction_restore $?' ERR
}
transaction_commit() { TX_ACTIVE=0; trap - EXIT ERR INT TERM; }
