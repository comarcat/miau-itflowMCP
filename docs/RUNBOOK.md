# Runbook de instalación y operación

## Alcance, precauciones y decisiones de red

El servicio comparte el LXC Debian 13 con ITFlow. No cambia Apache/nginx, PHP, MariaDB ni permisos de ITFlow. Se ejecuta como `miautrix-itflow-mcp`, en solo lectura por defecto. El instalador verifica que systemd oculte la raíz web de ITFlow, su `config.php` y el socket MariaDB desde el espacio de montaje del servicio. Si no puede probar esa separación, se detiene.

Por defecto, el MCP escucha únicamente en `127.0.0.1:8765`; los clientes remotos usan SSH. La opción LAN es explícita: una IP privada asignada a una interfaz, un CIDR de origen aprobado, certificado TLS con esa IP en SAN, CA privada y filtro de origen dentro del MCP mediante `MCP_ALLOWED_SOURCES`; no se instala firewall ni se cambia ninguna regla de red. La clave privada de la CA debe guardarse fuera del LXC; el servicio recibe solo el certificado público de CA, el certificado servidor y la clave servidor. No se publica nada en internet ni Cloudflare. Nunca desactive la validación TLS.

No se ha ejecutado el instalador ni se ha probado en un servidor real. No se han probado escrituras reales, aislamiento systemd dentro del LXC del owner, filtro LAN, conectividad TLS, Claude Code ni Codex contra el servicio.

## Preparar una release

En la máquina de desarrollo, con `uv` instalado y el lockfile revisado:

```bash
bash deploy/assemble-release.sh --output dist/miautrix-itflow-mcp-release-final4 --arch x86_64
(cd dist/miautrix-itflow-mcp-release-final4/deploy && sha256sum --check SHA256SUMS)
```

Use `--arch aarch64` si esa es la arquitectura confirmada del LXC. El ensamblador exporta `uv.lock` sin dependencias de desarrollo, descarga únicamente wheels binarios compatibles con CPython 3.13 y la arquitectura seleccionada, verifica hashes y registra el destino en `TARGET`. La descarga de PyPI pasa por `uv run` con pip fijado a 24.3.1; no ejecuta ni compila sdists. Si no existe un wheel binario adecuado, el ensamblado falla. La salida debe estar en un directorio ignorado por Git. Transfiera todo el directorio `dist/miautrix-itflow-mcp-release-final4` al LXC por un canal seguro; el servidor verifica `SHA256SUMS` y usa `pip --no-index --find-links wheelhouse --require-hashes`, sin descargar ni compilar como root.

Para repetir la prueba local de bundle en WSL Debian 13 (Python 3.13), ejecute `bash deploy/wsl-bundle-proof.sh` desde la raíz del worktree; requiere `uv` en WSL y no usa `sudo` ni contacta ITFlow.

## Instalar en modo loopback

Como root en el LXC, especifique las rutas reales detectadas para evitar ambigüedad. El modo de prueba no cambia archivos, usuarios, servicios ni permisos:

```bash
cd /ruta/miautrix-itflow-mcp-1.4
sudo python3 -I deploy/mcp_deploy.py --dry-run install --bundle deploy
sudo python3 -I deploy/mcp_deploy.py install --bundle deploy
```

Si falta un requisito, instálelo manualmente; el instalador solo imprime este comando:

```bash
apt-get update && apt-get install -y python3 python3-venv sqlite3 curl
```

Para instalaciones nuevas, `install` nunca inicia el servicio. Repetirlo con el mismo bundle no cambia nada. Configure el aislamiento y el modo de red con `configure`; despliegue versiones nuevas con `upgrade`.

## Instalar con acceso LAN y TLS

Este paso requiere decisión del owner sobre una IP privada y clientes autorizados. No adivine la IP ni el CIDR; reemplace `LXC_IP` y `ALLOWED_SOURCE_CIDR` por esos valores exactos. La IP del certificado SAN debe coincidir exactamente con la IP seleccionada. Cree una CA privada en una máquina administrativa protegida; mantenga la clave de CA fuera del LXC. Ejecute estos comandos en esa estación protegida, no en el LXC:

```bash
LXC_IP='IP_PRIVADA_ASIGNADA'
umask 077
mkdir -p ~/mcp-pki
cd ~/mcp-pki
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out mcp-ca.key
printf 'basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nextendedKeyUsage=serverAuth\nsubjectAltName=URI:urn:miautrix:mcp-private-ca\n' > ca.ext
openssl req -x509 -new -key mcp-ca.key -sha256 -days 3650 -subj "/CN=Miautrix MCP Private CA" -out mcp-private-ca.crt -extfile ca.ext
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out server.key
openssl req -new -key server.key -subj "/CN=$LXC_IP" -out server.csr
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:%s\n' "$LXC_IP" > server.ext
openssl x509 -req -in server.csr -CA mcp-private-ca.crt -CAkey mcp-ca.key -CAcreateserial -out server.crt -days 397 -sha256 -extfile server.ext
openssl x509 -in server.crt -noout -checkip "$LXC_IP"
openssl verify -CAfile mcp-private-ca.crt server.crt
```

Mantenga `mcp-ca.key` solo en la estación protegida, modo `0600`; no lo copie al LXC. Transfiera únicamente `server.crt`, `server.key` y el certificado público `mcp-private-ca.crt` al directorio root-only del LXC por el canal seguro de despliegue. El servicio no recibe la clave privada de CA.

Ejemplo de transferencia desde la estación protegida usando una cuenta administrativa del LXC:

```bash
ssh "admin@$LXC_IP" 'install -d -m 0700 "$HOME/mcp-upload"'
scp server.crt server.key mcp-private-ca.crt "admin@$LXC_IP:mcp-upload/"
ssh -t "admin@$LXC_IP" 'sudo install -d -o root -g root -m 0755 /etc/miautrix-itflow-mcp/tls && sudo install -o miautrix-itflow-mcp -g miautrix-itflow-mcp -m 0600 "$HOME/mcp-upload/server.key" /etc/miautrix-itflow-mcp/tls/server.key && sudo install -o root -g root -m 0644 "$HOME/mcp-upload/server.crt" /etc/miautrix-itflow-mcp/tls/server.crt && sudo install -o root -g root -m 0644 "$HOME/mcp-upload/mcp-private-ca.crt" /etc/miautrix-itflow-mcp/tls/client-ca.pem && rm -rf -- "$HOME/mcp-upload"'
```

Ejemplo para revisar un certificado que ya se emitió (reemplace rutas e IP):

```bash
openssl x509 -in server.crt -noout -checkip "$LXC_IP"
openssl verify -CAfile private-ca.crt server.crt
```

Instale dando todos los valores explícitamente. El instalador confirma que la IP pertenece a una interfaz local, el puerto está libre, certificado y CA encajan, y el servicio aplicará `MCP_ALLOWED_SOURCES`:

```bash
LXC_IP='IP_PRIVADA_ASIGNADA'
ALLOWED_SOURCE_CIDR='CIDR_PRIVADO_APROBADO'
sudo python3 -I deploy/mcp_deploy.py configure --bind "$LXC_IP" --allowed-sources "$ALLOWED_SOURCE_CIDR" --cert /etc/miautrix-itflow-mcp/tls/server.crt --key /etc/miautrix-itflow-mcp/tls/server.key --ca /etc/miautrix-itflow-mcp/tls/client-ca.pem --config /var/www/itflow/config.php --uploads /var/www/itflow/uploads --mariadb-dir /run/mysqld
```

Use los valores aprobados por el administrador. El propio MCP admite solo las direcciones de `MCP_ALLOWED_SOURCES` y rechaza otros pares antes de autenticar. No se instala firewall ni se cambia ninguna regla; la salida hacia DNS e ITFlow permanece disponible. Verifique desde una estación permitida y otra fuera de la lista. systemd puede rechazar espacios de nombres de montaje en un LXC sin nesting; si ocurre, el instalador se detiene en vez de relajar el aislamiento.

Renueve el certificado servidor antes de su vencimiento. En la estación que conserva la CA, reemita el certificado con la misma CA y el SAN IP original:

```bash
cd ~/mcp-pki
LXC_IP='IP_PRIVADA_ASIGNADA'
ALLOWED_SOURCE_CIDR='CIDR_PRIVADO_APROBADO'
umask 077
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out server-renewed.key
openssl req -new -key server-renewed.key -subj "/CN=$LXC_IP" -out server-renewed.csr
openssl x509 -req -in server-renewed.csr -CA mcp-private-ca.crt -CAkey mcp-ca.key -CAcreateserial -out server-renewed.crt -days 397 -sha256 -extfile server.ext
openssl x509 -in server-renewed.crt -noout -checkip "$LXC_IP"
openssl verify -CAfile mcp-private-ca.crt server-renewed.crt
ssh "admin@$LXC_IP" 'install -d -m 0700 "$HOME/mcp-upload"'
scp server-renewed.crt server-renewed.key mcp-private-ca.crt "admin@$LXC_IP:mcp-upload/"
ssh -t "admin@$LXC_IP" "sudo python3 -I /ruta/miautrix-itflow-mcp/deploy/mcp_deploy.py configure --bind $LXC_IP --allowed-sources $ALLOWED_SOURCE_CIDR --cert \"\$HOME/mcp-upload/server-renewed.crt\" --key \"\$HOME/mcp-upload/server-renewed.key\" --ca \"\$HOME/mcp-upload/mcp-private-ca.crt\" --config /var/www/itflow/config.php --uploads /var/www/itflow/uploads --mariadb-dir /run/mysqld && rm -rf -- \"\$HOME/mcp-upload\""
```

El comando `configure` instala la clave solo para el usuario del servicio y reinicia únicamente si ya estaba activo; si la comprobación falla, restaura la configuración previa. Mantenga la clave privada de CA fuera del LXC y no reemplace el certificado de CA durante una renovación ordinaria. Para cambiar la CA, distribuya confianza nueva a todos los clientes y planifique una rotación coordinada.

## Configuración, clave de ITFlow e identidades

Revise `/etc/miautrix-itflow-mcp/server.env`. El instalador crea el ejemplo solo si no hay uno; no lo sustituye. Edítelo sin exponerlo en la terminal:

```bash
sudoedit /etc/miautrix-itflow-mcp/server.env
```

Variables de `docs/ARCHITECTURE.md`, sección 7:

| Variable | Uso |
|---|---|
| `ITFLOW_BASE_URL` | URL HTTPS base, sin credenciales ni fragmento. Use el nombre incluido en el certificado. |
| `ITFLOW_API_KEY_FILE` o `ITFLOW_API_KEY` | Use el archivo protegido; defina solo una forma. |
| `ITFLOW_CA_FILE` | CA adicional para verificar TLS de ITFlow, por ejemplo Cloudflare Origin CA. |
| `ITFLOW_TIMEOUT_SECONDS` | Timeout por fase, 20 segundos por defecto. |
| `ITFLOW_APPROVER_USER_ID` | ID del owner/aprobador configurado para gates internos; opcional. |
| `ITFLOW_STATUS_MAP` | Mapeo explícito, por ejemplo `blocked=3`; nunca estados 4 o 5. |
| `MCP_IDENTITIES_FILE` | Ruta TOML de identidades; use `/etc/miautrix-itflow-mcp/identities.toml`. |
| `MCP_STDIO_IDENTITY` | Identidad usada con transporte stdio; no es necesaria en HTTP. |
| `MCP_ALLOWED_CLIENT_IDS` | Allowlist global, como `0` para uso interno. |
| `MCP_ALLOWED_PROJECT_IDS` | Allowlist global de proyectos; omítala si no restringe globalmente. |
| `MCP_READ_ONLY` | Déjelo `true` salvo una autorización explícita. |
| `MCP_DB_PATH` | `/var/lib/miautrix-itflow-mcp/state.sqlite3`. |
| `MCP_TRANSPORT` | `http` para este servicio. |
| `MCP_BIND`, `MCP_PORT` | Loopback por defecto, puerto 8765. LAN solo con TLS y parámetros explícitos del instalador. |
| `MCP_TLS_CERT_FILE`, `MCP_TLS_KEY_FILE` | Certificado servidor y clave privada; ambos o ninguno. La clave solo la puede leer el usuario del servicio. |
| `MCP_ALLOWED_HOSTS` | Hosts HTTP explícitos cuando aplique; para LAN incluya IP y puerto, sin `*` desnudo. |
| `MCP_ALLOWED_SOURCES` | Direcciones privadas o CIDR permitidos, separados por coma; obligatorio y explícito para LAN. |
| `MCP_ALLOWED_ORIGINS` | Orígenes de navegador permitidos; vacío si ningún navegador conecta. |

Instale la API key sin escribirla en el historial del shell ni mostrarla en pantalla:

```bash
sudo install -o miautrix-itflow-mcp -g miautrix-itflow-mcp -m 0600 /dev/null /etc/miautrix-itflow-mcp/itflow-api-key
sudo bash -c 'read -rsp "API key de ITFlow: " value; printf "\n" >&2; printf "%s\n" "$value" > /etc/miautrix-itflow-mcp/itflow-api-key; unset value; chown miautrix-itflow-mcp:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/itflow-api-key; chmod 0600 /etc/miautrix-itflow-mcp/itflow-api-key'
```

Cree una credencial bearer aleatoria para cada agente. El subcomando imprime el token y su hash una sola vez; cópielos directamente al gestor seguro y a `identities.toml`, sin guardarlos en historial ni tickets:

```bash
sudo -u miautrix-itflow-mcp /opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp new-token
```

Copie el SHA-256 que imprime `new-token` en `token_sha256`. Ejemplo completo (reemplace los valores ficticios):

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

No vuelva a calcular el hash: `new-token` ya lo imprime. Guarde el archivo con permisos estrictos:

```bash
sudo chown miautrix-itflow-mcp:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/identities.toml
sudo chmod 0600 /etc/miautrix-itflow-mcp/identities.toml
```

`new-token` ya imprime el hash; no se vuelve a calcular.

```bash
python3 -c 'import getpass,hashlib; print(hashlib.sha256(getpass.getpass("Token: ").encode()).hexdigest())'
```

Revise `MCP_ALLOWED_HOSTS` al configurar LAN; añada el host exacto `LXC_IP:8765` (IPv6 con corchetes), sin `*` desnudo. Mantenga `MCP_ALLOWED_ORIGINS` vacío salvo que se use un cliente web y se conozca su origen exacto.

## Comprobar y arrancar

Después de completar variables, key e identidades, ejecute la comprobación. El comando `check` valida solo la configuración; compruebe acceso a ITFlow con la herramienta `itflow_health`:

```bash
sudo miautrix-itflow-mcp-check
sudo systemctl enable --now miautrix-itflow-mcp.service
sudo systemctl status miautrix-itflow-mcp.service --no-pager
for i in $(seq 1 30); do curl --fail --silent --max-time 2 http://127.0.0.1:8765/healthz >/dev/null && systemctl is-active --quiet miautrix-itflow-mcp.service && break; sleep 1; done
sleep 3
sudo systemctl is-active --quiet miautrix-itflow-mcp.service && curl --fail http://127.0.0.1:8765/healthz
sudo ss -lntp | grep ':8765'
sudo systemd-analyze security miautrix-itflow-mcp.service
```

En modo LAN, ejecute este health check en el LXC con la CA pública:

```bash
for i in $(seq 1 30); do curl --cacert /etc/miautrix-itflow-mcp/client-ca.pem --fail --silent --max-time 2 "https://$LXC_IP:8765/healthz" >/dev/null && systemctl is-active --quiet miautrix-itflow-mcp.service && break; sleep 1; done
sleep 3
sudo systemctl is-active --quiet miautrix-itflow-mcp.service && curl --cacert /etc/miautrix-itflow-mcp/client-ca.pem --fail "https://$LXC_IP:8765/healthz"
```

Desde un cliente autorizado, use `curl --cacert private-ca.crt "https://$LXC_IP:8765/healthz"`. No debe haber listener en `0.0.0.0` ni `::`. Un LXC no privilegiado puede no permitir namespaces de montaje; la instalación se detiene si no verifica aislamiento. No quite el filtro ni exponga el servicio sin una ACL aprobada.

## Acceso remoto desde Claude Code, Codex y SSH

### LAN con TLS

Instale el certificado público de CA privada como raíz de confianza del sistema Windows o en el almacén que usa el cliente. No importe la clave privada de la CA. Defina la IP aprobada y pruebe primero la cadena:

```powershell
$env:LXC_IP = Read-Host 'IP privada aprobada del LXC'
$env:NODE_EXTRA_CA_CERTS = 'C:\certs\mcp-private-ca.crt'
curl.exe --cacert C:\certs\mcp-private-ca.crt "https://${env:LXC_IP}:8765/healthz"
```

Importe solo el certificado público de la CA en el almacén Trusted Root del usuario Windows actual y verifique el servidor antes de abrir cualquiera de los dos clientes:

```powershell
certutil.exe -user -addstore Root C:\certs\mcp-private-ca.crt
curl.exe --cacert C:\certs\mcp-private-ca.crt "https://${env:LXC_IP}:8765/healthz"
```

Pida el token sin mostrarlo y manténgalo solo en el entorno de ese proceso PowerShell. Inicie ambos clientes desde esta misma ventana; no ponga el token en argumentos ni en un archivo de configuración:

```powershell
$secure = Read-Host 'MCP token' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $env:MCP_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
```

Para Claude Code, añada este servidor HTTP al `.mcp.json` local del directorio desde el que ejecutará Claude Code. Claude Code expande `${MCP_TOKEN}` desde el entorno del proceso que lo inicia:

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

Añada `.mcp.json` a las reglas locales de ignore de ese directorio para que no se publique en Git; ejecute `claude` desde la misma ventana y revise `/mcp`. Para Codex, añada o mezcle estas entradas en `%USERPROFILE%\.codex\config.toml` sin sobrescribir otras tablas:

```toml
[mcp_servers.miautrix_itflow]
url = "https://<LXC-IP>:8765/mcp"
bearer_token_env_var = "MCP_TOKEN"
```

Ejecute `codex mcp list` y `codex` desde la misma sesión PowerShell. Claude Code documenta `NODE_EXTRA_CA_CERTS`; el cliente de Codex acepta CA adicional mediante `CODEX_CA_CERTIFICATE`, aunque su comportamiento con el certificado en el almacén de Windows queda **por comprobar** en la versión instalada. Para ambos, use el PEM entregado por el administrador y nunca desactive la validación TLS. En una sesión posterior, vuelva a pedir el token de forma oculta y abra el cliente desde esa sesión. Al terminar, ejecute `Remove-Item Env:MCP_TOKEN`, `Remove-Item Env:NODE_EXTRA_CA_CERTS` y `Remove-Item Env:CODEX_CA_CERTIFICATE`. Consulte la [documentación de Claude Code MCP](https://code.claude.com/docs/en/mcp), la [configuración de red y CA de Claude Code](https://code.claude.com/docs/en/network-config#custom-ca-certificates) y la [documentación de configuración MCP de Codex](https://developers.openai.com/codex/mcp) para los campos vigentes.

### SSH tunnel como alternativa

Desde Windows, abra una terminal PowerShell y mantenga el túnel activo:

```powershell
ssh -N -L 8765:127.0.0.1:8765 usuario-admin@IP_O_NOMBRE_DEL_LXC
```

Configure ambos clientes para conectar a `http://127.0.0.1:8765/mcp` con la configuración anterior y cambie su URL a este loopback. Mantenga el túnel activo y lance los clientes desde la sesión PowerShell que contiene `MCP_TOKEN`; cierre el túnel al terminar.

## ITFlow en el mismo host, DNS y certificado

Si el nombre público apunta a Cloudflare desde el LXC, conserve el nombre TLS pero haga que resuelva a la IP de origen local. Primero identifique qué certificado presenta actualmente el servidor (esto contacta al host configurado; ejecute solo en el servidor del owner):

```bash
openssl s_client -connect itflow.example.com:443 -servername itflow.example.com -showcerts </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
```

Edite `/etc/hosts` con `sudoedit /etc/hosts` y añada la IP de origen y el nombre que aparece en el certificado:

```text
ORIGIN_IP itflow.example.com
```

Configure `ITFLOW_BASE_URL=https://itflow.example.com`. Si el origen usa certificado Cloudflare Origin CA, guarde el certificado público de CA en un archivo dedicado y configure `ITFLOW_CA_FILE=/etc/ssl/certs/cloudflare-origin-ca.pem`. No instale ni use la clave privada de Cloudflare Origin CA en el MCP. Compruebe la ruta TLS antes de iniciar:

```bash
curl --cacert /etc/ssl/certs/cloudflare-origin-ca.pem https://itflow.example.com/
```

No use `curl -k`, `--insecure`, `verify=False` ni URLs HTTP para ITFlow remoto.

## Lectura de logs y cambios de modo

```bash
sudo journalctl -u miautrix-itflow-mcp.service --since today --no-pager
sudo journalctl -u miautrix-itflow-mcp.service -f
```

El log no debe contener keys, tokens, textos del ticket ni cuerpos de ITFlow. Mantenga escrituras apagadas editando `MCP_READ_ONLY=true` y reiniciando:

```bash
sudoedit /etc/miautrix-itflow-mcp/server.env
sudo systemctl restart miautrix-itflow-mcp.service
```

Para habilitar escrituras únicamente en el proyecto piloto, cambie a `MCP_READ_ONLY=false` después del backup de ITFlow y de G5, con autorización expresa del owner para esa ventana. G6 es la aprobación posterior de UAT y producción; no es requisito para ejecutar ese piloto. Reinicie y confirme el valor con el owner; los permisos de rol y scope siguen aplicando. Al terminar el piloto, restituya `true` y reinicie inmediatamente. Solo después de G6 puede el owner autorizar una ventana de escritura de producción. Esta unidad no usa `IPAddressDeny`; si un administrador añade filtrado IP de systemd, ese filtrado también afecta las salidas, así que permita DNS y destinos ITFlow y vuelva a ejecutar `check` más la comprobación health antes de darlo por válido.

## Rotación de key y tokens

La key actual de ITFlow caduca al empezar el **2026-12-31** y deja de funcionar desde el inicio de ese día. Cree y pruebe una key de reemplazo en ITFlow antes de esa fecha. Ingrésela con el procedimiento oculto de arriba, ejecute `check`, reinicie y compruebe `itflow_health`; luego revoque la anterior en ITFlow.

Para rotar un token, genere uno nuevo y copie el hash que imprime, actualice la identidad correspondiente y distribuya el token nuevo por gestor seguro. Ejecute `check`, reinicie y confirme lectura/escritura permitida según rol. Revoque/bloquee el token anterior del cliente; elimine el token anterior de los gestores donde se almacenó.

## Backup y restauración

La base y sus copias pertenecen a `miautrix-itflow-mcp`. Las copias de upgrade y rollback están en `/var/lib/miautrix-itflow-mcp/backups`, con directorio `0700` y archivos `0600`; el usuario root guarda solo el nombre, la versión de esquema y el SHA256 en `/var/lib/miautrix-itflow-mcp-deploy`. El helper root-owned usa SQLite backup API como el usuario del servicio, revisa integridad y nunca acepta una ruta de copia.

Programe un respaldo nocturno de SQLite. Cree `/usr/local/sbin/backup-miautrix-itflow-mcp-state` con `sudoedit`:

```bash
#!/usr/bin/env bash
set -euo pipefail
install -d -o root -g root -m 0700 /var/backups/miautrix-itflow-mcp
stopped=0
restart() { status=$?; trap - EXIT; if (( stopped )); then systemctl start miautrix-itflow-mcp.service || status=$?; fi; exit "$status"; }
trap restart EXIT
systemctl stop miautrix-itflow-mcp.service
stopped=1
runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /usr/local/lib/miautrix-itflow-mcp/database-helper.py backup --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/state.sqlite3 --name "scheduled-$(date -u +%Y%m%d).sqlite3"
```

Instale y programe el script:

```bash
sudo chmod 0750 /usr/local/sbin/backup-miautrix-itflow-mcp-state
sudo chown root:root /usr/local/sbin/backup-miautrix-itflow-mcp-state
sudoedit /etc/cron.d/miautrix-itflow-mcp-backup
```

Contenido del cron:

```cron
15 2 * * * root /usr/local/sbin/backup-miautrix-itflow-mcp-state
```

Copie las copias a almacenamiento protegido fuera del LXC usando el mecanismo de respaldo del owner. Este comando no cifra el archivo; aplique el cifrado del almacenamiento según el procedimiento del owner. El helper emite SHA256 y verifica integridad al crear/restaurar una copia.

Para restaurar, obtenga el archivo de respaldo desde almacenamiento protegido y colóquelo en `/tmp` fuera del directorio de estado. Ejecute todos los comandos en el LXC:

```bash
sudo systemctl stop miautrix-itflow-mcp.service
sudo cp /ruta/protegida/state-AAAA-MM-DD.sqlite3 /tmp/restore.sqlite3
sudo chmod 0644 /tmp/restore.sqlite3
sudo runuser -u miautrix-itflow-mcp -- cp /tmp/restore.sqlite3 /var/lib/miautrix-itflow-mcp/backups/restore.sqlite3
sudo sha256sum /tmp/restore.sqlite3
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /usr/local/lib/miautrix-itflow-mcp/database-helper.py integrity --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/backups/restore.sqlite3
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /usr/local/lib/miautrix-itflow-mcp/database-helper.py backup --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/state.sqlite3 --name "before-manual-restore-$(date -u +%Y%m%d%H%M%S).sqlite3"
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /usr/local/lib/miautrix-itflow-mcp/database-helper.py restore --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/state.sqlite3 --name restore.sqlite3 --sha256 SHA256_FROM_PREVIOUS_COMMAND
sudo runuser -u miautrix-itflow-mcp -- /opt/miautrix-itflow-mcp/current/venv/bin/python -I /usr/local/lib/miautrix-itflow-mcp/database-helper.py integrity --state-dir /var/lib/miautrix-itflow-mcp --database /var/lib/miautrix-itflow-mcp/state.sqlite3
sudo systemctl start miautrix-itflow-mcp.service
sudo systemctl is-active --quiet miautrix-itflow-mcp.service
curl --fail --silent http://127.0.0.1:8765/healthz
```

Use the SHA256 printed by the preceding `sha256sum` command in place of `SHA256_FROM_PREVIOUS_COMMAND`. The helper verifies that checksum and runs SQLite `integrity_check` before atomically replacing the database. Check `/healthz` using the configured TLS scheme and CA instead when MCP is in LAN/TLS mode.

El respaldo de SQLite no respalda ITFlow. Haga y verifique por separado el backup de ITFlow requerido por su checklist de mantenimiento antes del piloto.

## Actualizar y volver atrás

Antes de cada `install`, `configure`, `upgrade` o `rollback`, cree una snapshot del LXC y confirme que puede restaurarla. Si la máquina pierde energía durante una operación, el marcador se muestra con `status`; el MCP rechaza nuevas operaciones hasta que el owner restaure la snapshot o revise manualmente el servidor y use este comando para retirar únicamente el marcador:

```bash
sudo python3 -I /ruta/release/deploy/mcp_deploy.py status
sudo python3 -I /ruta/release/deploy/mcp_deploy.py clear-interrupted
```

`clear-interrupted` no repara archivos, base de datos ni estado del servicio. Úselo solo después de comprobar manualmente esos estados.

Transfiera y revise una nueva release bundle. El deployer detiene el servicio antes de crear una copia consistente con SQLite backup API como usuario de servicio:

```bash
cd /ruta/miautrix-itflow-mcp-nueva
sudo python3 -I deploy/mcp_deploy.py --dry-run upgrade --bundle deploy
sudo python3 -I deploy/mcp_deploy.py upgrade --bundle deploy
```

La actualización instala wheel/requirements con hashes, refresca el unit principal, conserva los drop-ins del owner, cambia release, y espera `/healthz` y estabilidad del unit antes de declarar éxito. En fallo vuelve automáticamente a release y base previas. Conserva tres releases y tres backups más recientes.

Para rollback manual, identifique la release anterior y ejecute el nombre exacto que figura bajo `releases/`:

```bash
ls -1 /opt/miautrix-itflow-mcp/releases
sudo python3 -I /ruta/release/deploy/mcp_deploy.py --dry-run rollback
sudo python3 -I /ruta/release/deploy/mcp_deploy.py rollback
```

Si `PRAGMA user_version` avanzó, el primer intento avisa que se restaurará el backup coincidente, tras guardar una copia de la DB actual. Revise la consecuencia y repita explícitamente con `--yes`:

```bash
sudo python3 -I /ruta/release/deploy/mcp_deploy.py --dry-run rollback --yes
sudo python3 -I /ruta/release/deploy/mcp_deploy.py rollback --yes
```

Las operaciones de auditoría agregadas desde ese backup no estarán en la base restaurada; la protección contra duplicados también olvidará sus claves. Conserve la copia previa para conciliación.

## Operación con estado `unknown`

No repita la mutación ni cambie el `operation_id`. Copie el `MCP-REF` de la auditoría local del MCP, abra la entidad correspondiente en ITFlow y use las herramientas MCP de lectura permitidas (`get_project`, `get_ticket`, `list_tasks`, `get_approval_status`, `list_documents`) según el caso. Busque `MCP-REF:...` en descripción/detalles/notas; en tareas use el nombre exacto del caso porque ITFlow no ofrece campo de referencia. El resultado guardado en auditoría del MCP identifica herramienta, entidad y estado sin registrar texto sensible.

Si la referencia o el cambio esperado aparece, registre que ITFlow aplicó la operación y pida al owner conciliar el estado con la auditoría. Para una nota, abra el ticket en la UI y revise sus respuestas/notas internas: el MCP no expone una herramienta de lectura de respuestas. Si no aparece o la lectura no permite demostrarlo, deje `unknown` para revisión humana. Una lectura sin coincidencia no prueba por sí sola que el POST no se aplicó. No ejecute SQL en ITFlow ni invente comandos API/CLI: no hay un comando CLI manual de conciliación.
