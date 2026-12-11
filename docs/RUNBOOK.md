# Runbook de instalación y operación

Este procedimiento es para el LXC Debian 13 que comparte ITFlow de producción. No ejecute ningún comando contra otro servidor. Confirme las rutas de ITFlow, la IP LAN y los equipos autorizados antes de cambiar configuración. El modo inicial es loopback y solo lectura. No se ha probado este procedimiento en un servidor real ni en el LXC no privilegiado del owner.

## 1. Snapshot y requisitos

**Dónde:** consola administrativa Proxmox. Cree una snapshot consistente del LXC antes de cada instalación, upgrade, rollback o cambio de red, y confirme cómo restaurarla. **Debe aparecer:** snapshot identificable y restauración disponible. Si Proxmox no confirma ambos, detenga el cambio.

**Dónde:** sesión SSH al LXC con terminal interactiva. La opción `-t` es necesaria para `sudo` remoto.

```bash
ssh -t admin@LXC_HOST
```

`preflight` no modifica el servidor y prueba las opciones de aislamiento de systemd. Si faltan paquetes, instálelos y repita:

```bash
sudo apt-get update && sudo apt-get install -y python3 python3-venv sqlite3 curl openssl iproute2
```

Si aparece que systemd rechazó namespaces (226/NAMESPACE), el owner decide si habilitar *nesting* para este LXC en Proxmox; no quite la protección. La prueba real de namespaces dentro del LXC del owner todavía no se ha hecho.

## 2. Crear y copiar el bundle

**Dónde:** máquina de desarrollo, desde la raíz del repositorio. Use `aarch64` solo si el administrador confirmó esa arquitectura. La carpeta `dist/` está ignorada por Git.

```bash
bash deploy/assemble-release.sh --output dist/miautrix-itflow-mcp-release --arch x86_64
(cd dist/miautrix-itflow-mcp-release/deploy && sha256sum --check SHA256SUMS)
scp -r dist/miautrix-itflow-mcp-release admin@LXC_HOST:/home/admin/
```

**Debe aparecer:** cada archivo termina en `OK`. Si falla el ensamblado o un hash, no copie el bundle; corrija el error y vuelva a generar una carpeta de salida vacía. El instalador verifica el bundle otra vez y pip instala solo desde los wheels locales con hashes.

## 3. Instalar (sin arrancar)

**Dónde:** sesión SSH del paso 1. Use el nombre real de la carpeta copiada. Primero confirme que las tres rutas del ejemplo coinciden con este servidor:

```bash
cd /home/admin/miautrix-itflow-mcp-release/deploy
sudo python3 -I mcp_deploy.py preflight
sudo install -d -o root -g root -m 0750 /etc/miautrix-itflow-mcp
sudo install -o root -g root -m 0600 /home/admin/miautrix-itflow-mcp-release/deploy/server.env.example /etc/miautrix-itflow-mcp/server.env
sudoedit /etc/miautrix-itflow-mcp/server.env
```

Confirme `WEB_CONFIG_FILE`, `WEB_UPLOADS_DIR` y `MARIADB_SOCKET_DIR` con el administrador de ITFlow; por defecto son `/var/www/itflow/config.php`, `/var/www/itflow/uploads` y `/run/mysqld`. El instalador requiere que existan y prueba el aislamiento en el unit. No cambia ni lee el contenido de ITFlow, Apache/nginx, PHP o MariaDB. También confirme que `ITFLOW_BASE_URL` usa un nombre incluido en el certificado presentado por ITFlow.

```bash
cd /home/admin/miautrix-itflow-mcp-release
sudo python3 -I deploy/mcp_deploy.py --dry-run install --bundle deploy
sudo python3 -I deploy/mcp_deploy.py install --bundle deploy
sudo python3 -I deploy/mcp_deploy.py status
```

`--dry-run` imprime que no hizo cambios. `install` crea usuario, entorno virtual sin red, configuración faltante, unit y release; no inicia ni habilita el servicio. Si falla, lea el primer error, no borre archivos a mano y vuelva a ejecutar `status`. Repetir `install` con el mismo bundle no cambia nada.

## 4. Guardar la clave de ITFlow

**Dónde:** LXC. El valor se lee sin eco ni argumento de shell y queda en el directorio de estado del usuario de servicio (`0600`). Nunca lo escriba en una línea de comando, historial, ticket o archivo dentro de `/root`.

```bash
sudo -u miautrix-itflow-mcp bash -c 'umask 077; IFS= read -r -s -p "API key de ITFlow: " key; printf "\n" >&2; printf "%s" "$key" > /var/lib/miautrix-itflow-mcp/itflow-api-key; unset key'
sudo stat -c '%a %U:%G %n' /var/lib/miautrix-itflow-mcp/itflow-api-key
```

Debe mostrar `600 miautrix-itflow-mcp:miautrix-itflow-mcp`. Si no, repita el ingreso como el usuario del servicio y corrija el modo con ese mismo usuario, no cambie permisos de ITFlow.

La key actual vence al inicio del **2026-12-31**; desde ese instante deja de funcionar. Prepare antes una key nueva en ITFlow, guárdela con el mismo procedimiento, ejecute `check`, reinicie y verifique `itflow_health` con el MCP; revoque la anterior en ITFlow cuando la nueva funcione.

## 5. Crear un token por cliente

**Dónde:** LXC. Repita para Codex, Claude Code, Hermes y cada cliente adicional. `new-token` imprime una vez el token y el hash; entregue el token por el gestor seguro y copie solo el hash a las identidades. No vuelva a calcularlo.

```bash
sudo -u miautrix-itflow-mcp /opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp new-token
sudo -u miautrix-itflow-mcp touch /var/lib/miautrix-itflow-mcp/identities.toml
sudo -u miautrix-itflow-mcp chmod 0600 /var/lib/miautrix-itflow-mcp/identities.toml
sudoedit /var/lib/miautrix-itflow-mcp/identities.toml
```

`touch` conserva el contenido si el archivo ya existe; añada el nuevo bloque `[[identity]]` al final sin reemplazar las identidades existentes. `new-token` ya imprime el hash que se pega en `token_sha256`.

Ejemplo TOML completo. Sustituya cada hash ficticio por el `sha256` que imprimió `new-token` y ajuste IDs revisados; no reutilice un token entre clientes.

```toml
[[identity]]
name = "codex-executor"
role = "executor"
token_sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
client_ids = [0]
project_ids = [12]
ticket_ids = [101, 102]

[[identity]]
name = "claude-reader"
role = "reader"
token_sha256 = "1111111111111111111111111111111111111111111111111111111111111111"
client_ids = [0]
project_ids = [12]
```

`reader` solo lee; `executor` requiere tickets o proyectos explícitos y puede hacer las mutaciones permitidas a ese rol; `orchestrator` y `owner` tienen los límites de la sección 6 de `ARCHITECTURE.md`. El MCP no aprueba gates humanos. Después del editor, compruebe modo y dueño:

```bash
sudo stat -c '%a %U:%G %n' /var/lib/miautrix-itflow-mcp/identities.toml
```

Debe ser `600 miautrix-itflow-mcp:miautrix-itflow-mcp`. Si no lo es, guarde el archivo con el usuario de servicio; no lo deje legible por grupo.

## 6. Elegir loopback o LAN con TLS

### Opción A: loopback (predeterminada)

**Dónde:** LXC. El listener solo queda en `127.0.0.1:8765`.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py set-network --loopback
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py check
```

**Debe aparecer:** validación de configuración correcta. `check` no contacta ITFlow; después de arrancar, la herramienta `itflow_health` verifica conectividad real. Si `check` falla, corrija el mensaje en `server.env` o `identities.toml` y repita.

### Opción B: LAN privada con TLS

El owner proporciona la IP privada local, CIDR o direcciones autorizadas y sus nombres de host. No adivine valores. El servicio valida origen con `MCP_ALLOWED_SOURCES`; no se instala firewall. El certificado servidor debe tener esa IP como SAN. La clave privada de CA nunca llega al LXC.

**Dónde:** estación administrativa protegida. Sustituya los valores de ejemplo antes de pegar. Guarde estos archivos en un directorio privado con modo `0700`.

```bash
umask 077
mkdir -p "$HOME/mcp-pki"
cd "$HOME/mcp-pki"
LXC_IP='IP_PRIVADA_APROBADA'
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out mcp-ca.key
printf '%s\n' 'basicConstraints=critical,CA:TRUE,pathlen:0' 'keyUsage=critical,keyCertSign,cRLSign' 'extendedKeyUsage=serverAuth' 'subjectAltName=URI:urn:miautrix:private-ca' > ca.ext
openssl req -x509 -new -key mcp-ca.key -sha256 -days 3650 -subj '/CN=Miautrix MCP private CA' -extfile ca.ext -out mcp-ca.crt
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out server.key
openssl req -new -key server.key -subj "/CN=$LXC_IP" -out server.csr
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:%s\n' "$LXC_IP" > server.ext
openssl x509 -req -in server.csr -CA mcp-ca.crt -CAkey mcp-ca.key -CAcreateserial -days 397 -sha256 -extfile server.ext -out server.crt
openssl x509 -in server.crt -noout -checkip "$LXC_IP"
openssl verify -CAfile mcp-ca.crt server.crt
```

**Debe aparecer:** `IP ... does match certificate` y `server.crt: OK`. Si no, no transfiera los archivos. Transfiera el certificado y clave servidor al LXC; instale la CA pública aparte. El staging temporal es root-owned y no escribible por el servicio; el usuario de servicio copia la clave privada a su estado `0600`.

```bash
scp server.crt server.key mcp-ca.crt admin@LXC_HOST:/home/admin/
ssh -t admin@LXC_HOST 'sudo install -d -o root -g root -m 0755 /usr/local/share/miautrix-itflow-mcp /var/lib/mcp-key-staging'
ssh -t admin@LXC_HOST 'sudo install -o root -g root -m 0644 /home/admin/mcp-ca.crt /usr/local/share/miautrix-itflow-mcp/mcp-ca.crt && sudo install -o root -g root -m 0644 /home/admin/mcp-ca.crt /usr/local/share/ca-certificates/miautrix-mcp-private-ca.crt && sudo update-ca-certificates && sudo install -o root -g root -m 0644 /home/admin/server.crt /usr/local/share/miautrix-itflow-mcp/server.crt && sudo install -o root -g miautrix-itflow-mcp -m 0640 /home/admin/server.key /var/lib/mcp-key-staging/server.key && sudo -u miautrix-itflow-mcp install -m 0600 /var/lib/mcp-key-staging/server.key /var/lib/miautrix-itflow-mcp/server.key && sudo rm -f /var/lib/mcp-key-staging/server.key /home/admin/server.key /home/admin/server.csr'
```

**Dónde:** LXC. Reemplace `ALLOWED_CIDRS` por los CIDR o IP aprobados, separados por coma. La operación prueba que la configuración es válida antes de reiniciar y restaura los valores anteriores si falla.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py set-network --bind IP_PRIVADA_APROBADA --allowed-sources ALLOWED_CIDRS --cert /usr/local/share/miautrix-itflow-mcp/server.crt --key /var/lib/miautrix-itflow-mcp/server.key
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

**Debe aparecer:** `service=active`, health healthy e aislamiento verificado. Si no, `status` indica el estado real y el servicio recupera la red anterior cuando fue posible. No quite el marcador sin revisar el servicio. Desde un equipo permitido confirme `/healthz`; desde uno fuera de la lista, `/mcp` debe responder `403`. Una solicitud sin token desde un origen permitido debe responder `401`. No debe haber escucha en `0.0.0.0` ni `::`.

La clave de CA permanece en la estación protegida. No reemplace la CA en una renovación corriente. **Dónde:** estación administrativa protegida. Repita con la misma IP SAN:

```bash
cd "$HOME/mcp-pki"
LXC_IP='IP_PRIVADA_APROBADA'
umask 077
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out server-renewed.key
openssl req -new -key server-renewed.key -subj "/CN=$LXC_IP" -out server-renewed.csr
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:%s\n' "$LXC_IP" > server-renewed.ext
openssl x509 -req -in server-renewed.csr -CA mcp-ca.crt -CAkey mcp-ca.key -CAcreateserial -days 397 -sha256 -extfile server-renewed.ext -out server-renewed.crt
openssl x509 -in server-renewed.crt -noout -checkip "$LXC_IP"
openssl verify -CAfile mcp-ca.crt server-renewed.crt
scp server-renewed.crt server-renewed.key admin@LXC_HOST:/home/admin/
```

**Dónde:** LXC. El primer comando copia el certificado a lectura pública; el usuario de servicio copia la clave desde un staging root-owned a su propio estado `0600`. La CA pública instalada y su confianza de sistema permanecen iguales.

```bash
ssh -t admin@LXC_HOST 'sudo install -o root -g root -m 0644 /home/admin/server-renewed.crt /usr/local/share/miautrix-itflow-mcp/server-renewed.crt && sudo install -o root -g miautrix-itflow-mcp -m 0640 /home/admin/server-renewed.key /var/lib/mcp-key-staging/server-renewed.key && sudo -u miautrix-itflow-mcp install -m 0600 /var/lib/mcp-key-staging/server-renewed.key /var/lib/miautrix-itflow-mcp/server-renewed.key && sudo rm -f /var/lib/mcp-key-staging/server-renewed.key /home/admin/server-renewed.key /home/admin/server-renewed.csr'
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py set-network --bind IP_PRIVADA_APROBADA --allowed-sources ALLOWED_CIDRS --cert /usr/local/share/miautrix-itflow-mcp/server-renewed.crt --key /var/lib/miautrix-itflow-mcp/server-renewed.key
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

Sustituya `IP_PRIVADA_APROBADA` y `ALLOWED_CIDRS` por los valores exactos. Verifique `/healthz` desde un cliente autorizado y conserve la fecha de vencimiento. Para cambiar la CA, distribuya primero la nueva CA pública a todos los clientes y planifique una rotación coordinada.

### TLS de ITFlow en el propio LXC

Si el certificado de ITFlow cubre un nombre DNS y el LXC no resuelve ese nombre, añada una entrada `/etc/hosts` con la IP privada de ITFlow y el nombre exacto del certificado; no desactive TLS. Cloudflare Origin CA se usa solo para verificar el origen TLS de ITFlow, no para exponer el MCP.

```bash
sudoedit /etc/hosts
openssl s_client -connect ITFLOW_IP:443 -servername ITFLOW_HOST -showcerts </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
```

En `/etc/hosts`, agregue `ITFLOW_IP ITFLOW_HOST`. El comando `openssl` muestra subject, issuer, fechas y SAN que presenta ese servidor. Si el nombre no coincide con `ITFLOW_BASE_URL`, pida corregir DNS/certificado. Si ITFlow usa Cloudflare Origin CA, obtenga el certificado CA oficial desde la cuenta del owner. En el LXC, cópielo y configure la variable así:

```bash
sudo install -o root -g root -m 0644 /home/admin/cloudflare-origin-ca.pem /usr/local/share/ca-certificates/cloudflare-origin-ca.crt
sudo update-ca-certificates
sudoedit /etc/miautrix-itflow-mcp/server.env
```

En el editor ponga `ITFLOW_CA_FILE=/usr/local/share/ca-certificates/cloudflare-origin-ca.crt`. No use el certificado servidor de ITFlow como CA.

## 7. Arrancar y comprobar

**Dónde:** LXC. Los comandos `check` y `start` usan el entorno del unit y el usuario del servicio.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py check
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py start
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

**Debe aparecer:** `check` informa configuración válida y que no contactó ITFlow; `start` inicia y habilita el unit solo después de health; `status` muestra activo, health e aislamiento. Para ITFlow use la herramienta MCP `itflow_health`. Si `start` falla, no borre la base ni restablezca el unit: consulte `status` y las últimas 20 líneas del journal que imprime el comando.

Lista de variables de `ARCHITECTURE.md`, sección 7:

| Variable | Uso |
|---|---|
| `ITFLOW_BASE_URL` | URL base HTTPS de ITFlow con nombre TLS válido. |
| `ITFLOW_API_KEY_FILE` o `ITFLOW_API_KEY` | Archivo de clave recomendado, o valor directo; no defina ambos. |
| `ITFLOW_CA_FILE` | CA adicional de ITFlow, por ejemplo Cloudflare Origin CA. |
| `ITFLOW_TIMEOUT_SECONDS` | Tiempo límite por fase. |
| `ITFLOW_APPROVER_USER_ID` | Usuario que aprueba gates; no habilita aprobación por MCP. |
| `ITFLOW_STATUS_MAP` | Mapeo explícito de estados semánticos. |
| `MCP_IDENTITIES_FILE` | Archivo TOML de identidades. |
| `MCP_STDIO_IDENTITY` | Identidad para stdio. |
| `MCP_ALLOWED_CLIENT_IDS` | Allowlist de clientes global. |
| `MCP_ALLOWED_PROJECT_IDS` | Allowlist global de proyectos; vacío significa sin límite global adicional. |
| `MCP_READ_ONLY` | `true` bloquea mutaciones; `false` solo con autorización y scopes revisados. |
| `MCP_DB_PATH` | Archivo SQLite de auditoría y duplicados. |
| `MCP_TRANSPORT` | `http` para este unit; `stdio` para uso directo. |
| `MCP_BIND` | Loopback por defecto o una IP privada local bajo TLS. |
| `MCP_PORT` | Puerto HTTP, 8765 por defecto. |
| `MCP_TLS_CERT_FILE` y `MCP_TLS_KEY_FILE` | Certificado servidor y clave; ambos o ninguno. |
| `MCP_ALLOWED_SOURCES` | Orígenes LAN permitidos, explícitos y separados por coma. |
| `MCP_ALLOWED_HOSTS` | Hosts HTTP permitidos; en LAN debe ser explícito. |
| `MCP_ALLOWED_ORIGINS` | Orígenes de navegador; vacío si no se usa navegador. |

## 8. Conectar clientes

### Windows: Claude Code y Codex en modo LAN

Instale solo el certificado público `mcp-ca.crt` en el almacén raíz del usuario Windows. `certutil` muestra un diálogo de confirmación; acepte solo si la huella fue verificada con el administrador. La clave privada de CA nunca se instala en Windows. Claude Code usa `NODE_EXTRA_CA_CERTS`; Codex tiene la variable `CODEX_CA_CERTIFICATE`. El uso del almacén de Windows por Codex queda **por comprobar** en su documentación oficial; use su variable específica. No desactive la validación de certificados.

```powershell
$env:LXC_IP = Read-Host 'IP privada del LXC'
certutil.exe -user -addstore Root C:\certs\mcp-ca.crt
$env:NODE_EXTRA_CA_CERTS = 'C:\certs\mcp-ca.crt'
$env:CODEX_CA_CERTIFICATE = 'C:\certs\mcp-ca.crt'
curl.exe --cacert C:\certs\mcp-ca.crt "https://${env:LXC_IP}:8765/healthz"
$secure = Read-Host 'Token MCP de este cliente' -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $env:MCP_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
```

La salida de `curl` debe ser `ok`. En Claude Code agregue a `.mcp.json` local del proyecto; no lo suba a Git:

```json
{
  "mcpServers": {
    "miautrix-itflow": {
      "type": "http",
      "url": "https://<LXC-IP>:8765/mcp",
      "headers": { "Authorization": "Bearer ${MCP_TOKEN}" }
    }
  }
}
```

Inicie `claude` desde la misma ventana PowerShell y compruebe `/mcp`. Documentación oficial: [Claude Code MCP](https://code.claude.com/docs/en/mcp) y [CA de red](https://code.claude.com/docs/en/network-config#custom-ca-certificates).

En `%USERPROFILE%\.codex\config.toml`, agregue sin borrar otras tablas:

```toml
[mcp_servers.miautrix_itflow]
url = "https://<LXC-IP>:8765/mcp"
bearer_token_env_var = "MCP_TOKEN"
```

Inicie `codex` desde esa ventana y revise el MCP. La documentación oficial de Codex confirma `bearer_token_env_var`; `CODEX_CA_CERTIFICATE` no está confirmado por ella, por eso queda **por comprobar**. Documentación: [Codex MCP](https://developers.openai.com/codex/mcp) y [configuración](https://developers.openai.com/codex/config).

### Hermes

Hermes Agent usa `~/.hermes/config.yaml`; el ejemplo documentado admite `headers`, sustitución `${VARIABLE}` desde `~/.hermes/.env` y `ssl_verify` con la ruta a un bundle CA. No comparta tokens entre clientes. Copie la CA pública a su carpeta Hermes y cree el archivo de token con el editor para no dejarlo en el historial de PowerShell:

```powershell
$hermesDir = Join-Path $env:USERPROFILE ".hermes"
New-Item -ItemType Directory -Force $hermesDir | Out-Null
scp admin@LXC_HOST:/usr/local/share/miautrix-itflow-mcp/mcp-ca.crt (Join-Path $hermesDir "mcp-ca.crt")
notepad (Join-Path $hermesDir ".env")
notepad (Join-Path $hermesDir "config.yaml")
icacls (Join-Path $hermesDir ".env") /inheritance:r /grant:r "${env:USERNAME}:(F)"
```

En `.env`, guarde `MCP_MIAUTRIX_ITFLOW_API_KEY=<token>` usando el token propio de Hermes. En `config.yaml`, agregue esta entrada sin borrar otros servidores:

```yaml
mcp_servers:
  miautrix_itflow:
    url: "https://<LXC-IP>:8765/mcp"
    headers:
      Authorization: "Bearer ${MCP_MIAUTRIX_ITFLOW_API_KEY}"
    ssl_verify: "C:/Users/<USUARIO>/.hermes/mcp-ca.crt"
```

Reemplace `<LXC-IP>` y `<USUARIO>` por valores reales; no quite `ssl_verify` ni desactive la verificación. La documentación de Hermes describe esa forma de CA bundle; confirme con `hermes mcp test miautrix_itflow` que la versión instalada en Windows acepta la ruta y presenta el certificado válido. Si la prueba falla, no conecte Hermes por LAN; use la alternativa SSH solo en modo loopback. Referencia: [Hermes Agent MCP](https://hermesagent.com/docs/user-guide/features/mcp) y [referencia de configuración](https://hermesagent.com/docs/reference/mcp-config-reference).

### Alternativa SSH solo en modo loopback

Con MCP en loopback, desde Windows:

```powershell
ssh -N -L 8765:127.0.0.1:8765 admin@LXC_HOST
```

Configure el cliente como `http://127.0.0.1:8765/mcp` y use su bearer token. Mantenga esa ventana abierta. El túnel anterior es solo para modo loopback; no lo use cuando el MCP esté en LAN/TLS.

## 9. Activar escrituras y volver a solo lectura

El estado inicial es `MCP_READ_ONLY=true`. G5 exige instalación de prueba, rollback probado y autorización del owner para escribir solo en el proyecto piloto. Después de snapshot, backup de ITFlow y scopes del piloto revisados, edite y reinicie:

```bash
sudoedit /etc/miautrix-itflow-mcp/server.env
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py check
sudo systemctl restart miautrix-itflow-mcp.service
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

Cambie únicamente `MCP_READ_ONLY=true` a `false`. Use el MCP solo durante la ventana piloto autorizada; confirme cambios en ITFlow. Al acabar, restablezca `true` y reinicie con los mismos comandos. A16 prueba lectura y escritura permitidas y rechazadas por rol. G6 es la decisión posterior del owner: UAT aceptado y producción autorizada.

## 10. Upgrade y rollback

Antes de actualizar cree snapshot y copie/verifique el bundle como en los pasos 1 y 2. **Dónde:** LXC.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py upgrade --bundle /home/admin/miautrix-itflow-mcp-release/deploy
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

**Debe aparecer:** release nueva, servicio activo, health e aislamiento correctos. El servicio detenido antes del upgrade queda detenido. Si el comando falla, revisa el resumen de recuperación y `status`; no cambies symlinks ni unit manualmente.

Para volver a la versión anterior:

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py rollback
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py rollback --yes
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

El primer rollback muestra qué operaciones se perderían si el esquema cambió y se detiene antes de cambiar nada. Revise el aviso y el estado; repita con `--yes` solo si acepta restaurar la base de esa versión y perder las operaciones/auditoría y claves de duplicado posteriores. Conserve la copia de la base actual para conciliación manual. Si falla la recuperación del release o de la DB, el error indica qué estado quedó y el siguiente comando; no borre copias.

## 11. Backup y restauración

`backup` crea una copia coherente con SQLite backup API como usuario de servicio y conserva las 14 últimas. Se guardan en `/var/lib/miautrix-itflow-mcp/backups`, no están cifradas por este programa. Para un horario, agregue una tarea diaria en el programador de backups del host que ejecute:

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py backup
```

Debe imprimir nombre, SHA-256 y versión de esquema. Copie además el directorio de backups a almacenamiento del owner protegido y cifrado allí. El backup SQLite del MCP no respalda ITFlow: ejecute también el backup propio de ITFlow antes de escrituras piloto.

Para restauración manual, elija nombre y hash del resultado de `backup`; primero detenga el servicio, haga una copia actual, restaure con el helper incluido y compruebe integridad:

```bash
sudo systemctl stop miautrix-itflow-mcp.service
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /opt/miautrix-itflow-mcp/current/database_helper.py backup --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/operations.sqlite3 --name before-manual-restore.sqlite3
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /opt/miautrix-itflow-mcp/current/database_helper.py restore --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/operations.sqlite3 --name BACKUP_NAME --sha256 BACKUP_SHA256
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /opt/miautrix-itflow-mcp/current/database_helper.py integrity --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/operations.sqlite3
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py start
```

Sustituya `BACKUP_NAME` y `BACKUP_SHA256` por valores exactos; no pegue literalmente los marcadores. `integrity` debe informar `ok`. Si falla, deje el servicio detenido y conserve ambas copias. La restauración olvida operaciones y claves de duplicado posteriores al backup.

## 12. Desinstalar

Solo con autorización del owner y después de snapshot. `uninstall` detiene y quita el unit, releases y usuario; conserva configuración, base SQLite y backups.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py uninstall --yes
```

Debe indicar que conserva `/etc/miautrix-itflow-mcp`, `/var/lib/miautrix-itflow-mcp` y `/var/lib/miautrix-itflow-mcp-deploy`. Si no, deténgase y revise el estado antes de limpiar datos manualmente.

## 13. Problemas y `unknown`

Para ver versión activa, unit cargado, health, aislamiento, backup y marcador:

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo journalctl -u miautrix-itflow-mcp.service -n 20 --no-pager
```

`check` solo valida configuración y base; no contacta ITFlow. Use `itflow_health` desde el cliente MCP para comprobar su acceso. Si tras una interrupción aparece marcador, compare release, unit, proceso, modo de servicio y DB con la snapshot; la recuperación tras pérdida de energía es restaurar la snapshot del LXC según D-18. `clear-interrupted` solo borra el marcador después de esa revisión; no repara nada.

Si una operación queda `unknown`, no la repita ni cambie `operation_id`. Use la lectura MCP disponible (`get_project`, `get_ticket`, `list_tasks`, `get_approval_status`, `list_documents`) para buscar el `MCP-REF` de la auditoría local en la entidad ITFlow. Las tareas se buscan por nombre exacto; una nota interna se confirma desde la UI del ticket porque no hay herramienta para leer respuestas. Si no se puede confirmar, deje el caso para conciliación humana: ausencia de referencia no demuestra que el POST no se aplicó. No ejecute SQL en ITFlow ni invente comandos CLI.

### Pruebas pendientes en servidor real

No se ha instalado en el servidor del owner. El live test se ejecutó contra systemd real en la distro desechable `miau-itflow-test`; no demuestra que un LXC Proxmox no privilegiado permita los mismos namespaces, ni prueba acceso real a ITFlow, escritura productiva o interacción real con Claude Code, Codex o Hermes.
