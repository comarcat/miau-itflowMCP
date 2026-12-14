# Runbook de instalación y operación

Este procedimiento es para el LXC Debian 13 que comparte ITFlow de producción. No ejecute ningún comando contra otro servidor. Confirme las rutas de ITFlow, la IP LAN y los equipos autorizados antes de cambiar configuración. El modo inicial es loopback y solo lectura. Este procedimiento **se ejecutó completo en el LXC 10.11.1.30 el 2026-12-12**: `preflight` pasó, el aislamiento quedó verificado dentro del namespace real del servicio y el MCP responde por TLS en LAN. Lo que sigue sin probar ahí es la escritura productiva y la interacción real con Claude Code y Codex.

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

> **No cambie `MCP_DB_PATH` después de instalar.** El esquema de la base se prepara durante
> `install`. Si apunta la variable a un archivo distinto más tarde, `check` seguirá devolviendo 0
> pero `start` fallará con 1 sin crear la base, y repetir `install` con el mismo bundle no la
> preparará porque unidad y versión ya coinciden. Si necesita moverla, desinstale y vuelva a
> instalar con la ruta definitiva (ERR-037).

**Dónde:** sesión SSH del paso 1. Use el nombre real de la carpeta copiada. Primero confirme que las tres rutas del ejemplo coinciden con este servidor:

```bash
cd /home/admin/miautrix-itflow-mcp-release/deploy
sudo python3 -I mcp_deploy.py preflight
sudo install -d -o root -g root -m 0750 /etc/miautrix-itflow-mcp
sudo install -o root -g root -m 0600 /home/admin/miautrix-itflow-mcp-release/deploy/server.env.example /etc/miautrix-itflow-mcp/server.env
sudoedit /etc/miautrix-itflow-mcp/server.env
```

Confirme `WEB_CONFIG_FILE`, `WEB_UPLOADS_DIR` y `MARIADB_SOCKET_DIR` con el administrador de ITFlow; los valores del ejemplo son `/var/www/itflow/config.php`, `/var/www/itflow/uploads` y `/run/mysqld`, pero **en el LXC 10.11.1.30 ITFlow vive en `/var/www/flow.miautrix.tech`**, asi que los dos primeros son `/var/www/flow.miautrix.tech/config.php` y `/var/www/flow.miautrix.tech/uploads`. El tercero si es `/run/mysqld`. El instalador requiere que existan y prueba el aislamiento en el unit. No cambia ni lee el contenido de ITFlow, Apache/nginx, PHP o MariaDB. Para D-20, `ITFLOW_BASE_URL` queda en `http://127.0.0.1` y `ITFLOW_HOST_HEADER` en `flow.miautrix.tech`: el tráfico al servidor web de ITFlow permanece dentro del LXC por loopback.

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

**Debe aparecer:** la línea `Configuración válida; no se contactó ITFlow.` Si no imprime nada, algo está mal: el comando siempre habla. `check` no contacta ITFlow; después de arrancar, la herramienta `itflow_health` verifica conectividad real. Si `check` falla, corrija el mensaje en `server.env` o `identities.toml` y repita.

### Opción B: LAN privada con TLS

La dirección pública del MCP es `mcp-flow.miautrix.tech`. En Cloudflare, cree o conserve el registro A de esa zona apuntando a la IP privada LAN del LXC (10.11.1.30 según D-21, verifíquela antes de aplicar) y deje la nube gris (**DNS only**). No active el proxy naranja: el DNS público puede mostrar la IP privada, pero esa dirección no es alcanzable desde Internet. La IP de escucha y las direcciones de origen se pasan explícitamente al deployer; verifique los valores aprobados con el owner antes de ejecutar.

**Dónde:** panel de Cloudflare. En SSL/TLS → Origin Server → Create Certificate, cree un certificado Origin para `mcp-flow.miautrix.tech`, con validez de 730 días. Descargue y transfiera el certificado y su clave privada PEM al LXC por un canal administrativo seguro. No comparta la clave ni la coloque en el repositorio. El servidor recibe el certificado hoja (un solo certificado); no agregue la raíz Cloudflare al archivo del servidor.

Cloudflare publica la raíz RSA `origin_ca_rsa_root.pem` en `https://developers.cloudflare.com/ssl/static/origin_ca_rsa_root.pem` (SHA-256 `91A8A5567EFA6BF941162AA806B3BA476AADDF7867640E53053B35FB225A5DAE`). Descárguela desde un equipo cliente y guárdela como archivo PEM. No la instale en el almacén global del sistema: `certutil.exe -user -addstore Root` abre un diálogo de confirmación y ampliaría la confianza a otros programas.

En Windows PowerShell, descárguela y compare el hash que imprime con el anterior:

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\certs" | Out-Null
Invoke-WebRequest -Uri 'https://developers.cloudflare.com/ssl/static/origin_ca_rsa_root.pem' -OutFile "$env:USERPROFILE\certs\origin_ca_rsa_root.pem"
(Get-FileHash "$env:USERPROFILE\certs\origin_ca_rsa_root.pem" -Algorithm SHA256).Hash
```


Claude Code usa `NODE_EXTRA_CA_CERTS` para añadir esta raíz al conjunto de Node. Codex CLI admite `CODEX_CA_CERTIFICATE`, con `SSL_CERT_FILE` como alternativa; la variable específica tiene precedencia. Ambas variables seleccionan un bundle PEM para Codex. Hermes Agent en Windows usa el almacén de certificados de Windows y su cliente principal no documenta una variable CA por proceso; por eso no se puede limitar ahí la raíz Origin sin soporte específico. Las llamadas Python `requests`/`urllib` de Hermes sí pueden leer `REQUESTS_CA_BUNDLE` o `SSL_CERT_FILE`, pero esas variables reemplazan el bundle predeterminado y no configuran el cliente MCP principal. No afirme que resuelven la confianza del MCP Hermes.

`NODE_EXTRA_CA_CERTS` y `CODEX_CA_CERTIFICATE` **añaden** esta raíz a las que el cliente ya confiaba, así que no hay que concatenar nada. Las variables de estilo OpenSSL (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`) **reemplazan** el conjunto por omisión: si usa una de esas en un equipo Linux, el archivo tiene que contener también las raíces del sistema, o ese proceso dejará de validar cualquier otro sitio. Solo en ese caso, y en el equipo donde vaya a usarlas:

```bash
cat /etc/ssl/certs/ca-certificates.crt "$HOME/certs/origin_ca_rsa_root.pem" \
  > "$HOME/certs/mcp-ca-bundle.pem"
```

Y apunte la variable a `mcp-ca-bundle.pem`, no a la raíz sola.

Use la IP privada que pertenece a una interfaz del LXC y las fuentes explícitas aprobadas. Ajuste las rutas de los dos PEM al lugar donde los transfirió:

```bash
MCP_BIND='IP_PRIVADA_DEL_LXC'
MCP_ALLOWED_SOURCES='CIDR_O_IPS_APROBADAS'
MCP_CERT='/home/admin/mcp-origin.pem'
MCP_KEY='/home/admin/mcp-origin-key.pem'
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py configure-public-tls --bind "$MCP_BIND" --allowed-sources "$MCP_ALLOWED_SOURCES" --cert "$MCP_CERT" --key "$MCP_KEY"
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

El deployer comprueba nombre, clave, vigencia, IP local y puerto antes de cambiar archivos. El par instalado queda bajo `/etc/miautrix-itflow-mcp/tls/current/` (D-25, directorio padre de root): `fullchain.pem` en modo 0640 `root:servicio` y `server-key.pem` en modo 0600 del servicio. Elimine su copia transferida cuando el comando termine correctamente. `MCP_ALLOWED_SOURCES` filtra las conexiones entrantes; no se cambia firewall ni reglas de ITFlow. Anote en el calendario la fecha `not-after` que muestra `status`. Cloudflare no renueva ni avisa por este despliegue. Cuando se acerque la fecha, cree un nuevo certificado y reemplace ambos PEM con el mismo comando `configure-public-tls`; nunca reutilice una clave vencida ni cambie a HTTP. El certificado actual del owner vence el **2041-12-07**, así que el aviso de 30 días no va a sonar en mucho tiempo: la fecha en el calendario es la única protección real.

Cada aplicación debe confiar en la raíz Origin solo para su propio proceso. En PowerShell, para Claude Code:

```powershell
$env:NODE_EXTRA_CA_CERTS = 'C:\Users\OWNER\certs\origin_ca_rsa_root.pem'
claude mcp add --transport http itflow https://mcp-flow.miautrix.tech:8765/mcp
```

Para Codex CLI, conecte el MCP desde la misma ventana PowerShell con el bundle específico:

```powershell
[Environment]::SetEnvironmentVariable("CODEX_CA_CERTIFICATE", "$env:USERPROFILE\certs\origin_ca_rsa_root.pem", "User")
[Environment]::SetEnvironmentVariable("MIAUTRIX_MCP_TOKEN", "TOKEN_DEL_CLIENTE", "User")
codex mcp add miautrix_itflow --url https://mcp-flow.miautrix.tech:8765/mcp --bearer-token-env-var MIAUTRIX_MCP_TOKEN
```

Para Codex las dos variables tienen que estar en el ámbito `User` de Windows, no definidas con
`$env:` en una ventana: el proceso que abre la conexión no hereda el entorno de esa ventana, y el
síntoma es un fallo de negociación TLS con el servidor ya registrado y habilitado. Después de
definirlas, reinicie Codex por completo (ERR-044).

Codex toma el token desde `MCP_TOKEN` como se describe abajo. Hermes Agent no tiene actualmente una variable de confianza por proceso documentada para su cliente MCP principal; no importe la raíz al almacén global para compensarlo. Referencias oficiales: [Cloudflare Origin CA](https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/), [Claude Code CA](https://code.claude.com/docs/en/network-config#custom-ca-certificates), [Codex CA](https://learn.chatgpt.com/docs/config-file/environment-variables), [Hermes TLS](https://hermesagent.com/docs/user-guide/security). No desactive validación de certificados.

El par TLS en uso vive en `/etc/miautrix-itflow-mcp/tls/current/fullchain.pem` y `/etc/miautrix-itflow-mcp/tls/current/server-key.pem`. `current` es un enlace a una generación `gen-...`: el deployer escribe el par nuevo completo en una generación aparte, comprueba que certificado y clave **cargan juntos**, y solo entonces mueve el enlace con una única operación atómica. Por eso un corte en cualquier instante deja la generación anterior completa o la nueva completa, nunca dos archivos que no se corresponden.

Para pasar a LAN use siempre `configure-public-tls`, no `set-network --bind`: ese ultimo nacio para un certificado LAN con la IP en el SAN y, antes del arreglo de ERR-042 y ERR-043, se caia sin los dos PEM y rechazaba el certificado de origen de Cloudflare por no llevar la IP. Ya acepta un certificado que cubra el nombre publico, pero el camino probado en servidor real es `configure-public-tls`.

Si se interrumpe el comando, **repita exactamente el mismo comando, con las mismas rutas de sus dos PEM**. El reintento recupera el estado anterior y después continúa con los archivos que usted indicó; no se queda a medias.

Mientras el registro de interrupción exista, el servicio **no arranca**, ni a mano ni al reiniciar el contenedor: la unidad se detiene antes de encender el MCP e imprime en el journal `MCP detenido: hay una operación interrumpida; repita el comando de despliegue.` Eso es correcto y es deliberado — preferimos un servicio detenido con una razón legible a uno que falla tres veces y se rinde sin decir por qué. `start` y `set-network` también se niegan y le piden repetir el comando interrumpido. **No borre `interrupted.json`.**

**Desde el 2026-12-12 este no es el camino por el que entran los clientes.** Delante del listener de la LAN hay un túnel de Cloudflare (D-27) y los clientes usan `https://mcp-flow.miautrix.tech/mcp`, sin puerto y con certificado público. Lo de abajo describe la comprobación directa contra el listener, que sigue siendo válida para diagnosticar, y la confianza por proceso que ese camino exige. Para el camino real, y por qué se cambió, vea D-27 y S-16 de SECURITY.md.

Desde un cliente autorizado, `https://mcp-flow.miautrix.tech:8765/healthz` debe presentar el certificado Origin validado con la raíz confiada por proceso y responder `{"status":"ok"}`. Confirme también que el MCP solo escucha en la IP configurada y no en `0.0.0.0` ni `::`; una solicitud sin token desde un origen permitido debe dar `401`, y desde una dirección no permitida debe dar `403` aunque el token sea válido.

### TLS de ITFlow en el propio LXC

Si el certificado de ITFlow cubre un nombre DNS y el LXC no resuelve ese nombre, añada una entrada `/etc/hosts` con la IP privada de ITFlow y el nombre exacto del certificado; no desactive TLS.

```bash
sudoedit /etc/hosts
openssl s_client -connect ITFLOW_IP:443 -servername ITFLOW_HOST -showcerts </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
```

En `/etc/hosts`, agregue `ITFLOW_IP ITFLOW_HOST`. El comando `openssl` muestra subject, issuer, fechas y SAN que presenta ese servidor. Si el nombre no coincide con `ITFLOW_BASE_URL`, pida corregir DNS/certificado. Si ITFlow usa Cloudflare Origin CA, obtenga el certificado CA oficial desde la cuenta del owner. En el LXC, cópielo y configure la variable así:

```bash
sudo install -o root -g root -m 0644 /home/admin/cloudflare-origin-ca.pem /etc/miautrix-itflow-mcp/cloudflare-origin-ca.pem
sudoedit /etc/miautrix-itflow-mcp/server.env
```

En el editor ponga `ITFLOW_CA_FILE=/etc/miautrix-itflow-mcp/cloudflare-origin-ca.pem`. No use el certificado servidor de ITFlow como CA.

## 7. Arrancar y comprobar

**Dónde:** LXC. Los comandos `check` y `start` usan el entorno del unit y el usuario del servicio.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py check
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py start
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

**Debe aparecer:** `check` imprime `Configuración válida; no se contactó ITFlow.`; `start` inicia y habilita el unit solo después de health; `status` muestra activo, health e aislamiento. Para ITFlow use la herramienta MCP `itflow_health`. Si `start` falla, no borre la base ni restablezca el unit: consulte `status` y las últimas 20 líneas del journal que imprime el comando.

Lista de variables de `ARCHITECTURE.md`, sección 7:

| Variable | Uso |
|---|---|
| `ITFLOW_BASE_URL` | URL base de ITFlow; D-20 usa `http://127.0.0.1` dentro del LXC. |
| `ITFLOW_HOST_HEADER` | Nombre virtual de ITFlow; en D-20 es `flow.miautrix.tech` mientras la URL permanece en loopback. |
| `ITFLOW_API_KEY_FILE` o `ITFLOW_API_KEY` | Archivo de clave recomendado, o valor directo; no defina ambos. |
| `ITFLOW_CA_FILE` | CA adicional de ITFlow, por ejemplo Cloudflare Origin CA. |
| `ITFLOW_TIMEOUT_SECONDS` | Tiempo límite por fase. |
| `ITFLOW_APPROVER_USER_ID` | Usuario que aprueba gates; no habilita aprobación por MCP. |
| `ITFLOW_STATUS_MAP` | Mapeo explícito de estados semánticos. |
| `MCP_IDENTITIES_FILE` | Archivo TOML de identidades. |
| `MCP_STDIO_IDENTITY` | Identidad para stdio. |
| `MCP_ALLOWED_CLIENT_IDS` | Allowlist de clientes global. Un cliente necesita estar **aquí y además** en `client_ids` de la identidad: `Policy.allows` exige los dos. Si falta en cualquiera de los dos, sus entidades desaparecen de los listados **sin aviso**, por diseño; `itflow_health` informa al llamante de su alcance efectivo. |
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

El certificado es Cloudflare Origin, no una cadena pública. Claude Code y Codex confían la raíz desde el proceso configurado arriba; no la importe al almacén de Windows. `certutil.exe -user -addstore Root` mostraría un diálogo de confirmación y no debe usarse para esta raíz. Mantenga separados los tokens por cliente y no incluya tokens en argumentos de proceso.

```powershell
$env:MCP_HOST = 'mcp-flow.miautrix.tech'
curl.exe --cacert "$env:USERPROFILE\certs\origin_ca_rsa_root.pem" `
  "https://${env:MCP_HOST}:8765/healthz"
$secure = Read-Host 'Token MCP de este cliente' -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $env:MCP_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
```

La salida de `curl` debe ser `{"status":"ok"}`. El `--cacert` es obligatorio: la raíz Origin no está en el almacén del sistema, y sin él `curl` termina con código 60. Que falle sin `--cacert` es la señal de que la raíz **no** quedó instalada globalmente, que es lo que queremos.

**Use el `curl` de Git para Windows o el de WSL, no el `curl.exe` del sistema.** El de Windows usa Schannel, que interpreta `--cacert` de otra manera y puede terminar en 60 con `revocation status is unknown` aunque todo esté bien. Esto solo afecta a esta comprobación manual: Claude Code valida con el OpenSSL de Node y Codex con rustls, y ninguno de los dos pasa por Schannel. El certificado de origen de Cloudflare sí publica OCSP (`ocsp.cloudflare.com`) y CRL (`crl.cloudflare.com`), así que la revocación es verificable desde un equipo con salida a Internet. Genere un token propio para cada cliente con `miautrix-itflow-mcp new-token` en el LXC; la herramienta imprime el bearer y su hash una sola vez. En Claude Code agregue a `.mcp.json` local del proyecto; no lo suba a Git:

```json
{
  "mcpServers": {
    "miautrix-itflow": {
      "type": "http",
      "url": "https://mcp-flow.miautrix.tech:8765/mcp",
      "headers": { "Authorization": "Bearer ${MCP_TOKEN}" }
    }
  }
}
```

Inicie `claude` desde la misma ventana PowerShell y compruebe `/mcp`. Documentación oficial: [Claude Code MCP](https://code.claude.com/docs/en/mcp) y [CA de red](https://code.claude.com/docs/en/network-config#custom-ca-certificates).

En `%USERPROFILE%\.codex\config.toml`, agregue sin borrar otras tablas:

```toml
[mcp_servers.miautrix_itflow]
url = "https://mcp-flow.miautrix.tech:8765/mcp"
bearer_token_env_var = "MCP_TOKEN"
```

Inicie `codex` desde esa ventana y revise el MCP. La documentación oficial confirma `bearer_token_env_var` y `CODEX_CA_CERTIFICATE`; al cambiar la variable, cierre y vuelva a iniciar Codex para que el proceso la herede. Documentación: [Codex MCP](https://developers.openai.com/codex/mcp) y [variables de entorno](https://learn.chatgpt.com/docs/config-file/environment-variables).

### Hermes

**Hermes queda fuera por ahora.** Su cliente principal en Windows valida TLS contra el almacén de certificados del sistema y no documenta una variable de CA por proceso. Con un certificado Cloudflare Origin eso dejaría una sola salida: importar la raíz de Cloudflare al almacén de Windows, y entonces **cualquier** programa de ese equipo aceptaría cualquier certificado que Cloudflare emita, para cualquier nombre. No vale la pena por un cliente de prueba.

Consecuencia a registrar: el caso de aceptación A16 solo podrá validarse con Claude Code y Codex. La definición lo permite — A16 exige validar los clientes que se declaren soportados — pero declarar a Hermes no soportado en v0.1 es una reducción de alcance y la decide el owner.

Los pasos siguientes quedan documentados para cuando Hermes ofrezca una raíz por proceso, o si el owner acepta el costo del almacén global. **No los aplique todavía.** No comparta tokens entre clientes. Cree el archivo del bearer con el editor para no dejarlo en el historial de PowerShell:

```powershell
$hermesDir = Join-Path $env:USERPROFILE ".hermes"
New-Item -ItemType Directory -Force $hermesDir | Out-Null
notepad (Join-Path $hermesDir ".env")
notepad (Join-Path $hermesDir "config.yaml")
icacls (Join-Path $hermesDir ".env") /inheritance:r /grant:r "${env:USERNAME}:(F)"
```

En `.env`, guarde `MCP_MIAUTRIX_ITFLOW_API_KEY=<token>` usando el token propio de Hermes. En `config.yaml`, agregue esta entrada sin borrar otros servidores:

```yaml
mcp_servers:
  miautrix_itflow:
    url: "https://mcp-flow.miautrix.tech:8765/mcp"
    headers:
      Authorization: "Bearer ${MCP_MIAUTRIX_ITFLOW_API_KEY}"
```

Use el token propio de Hermes creado con `new-token` y mantenga activa la verificación TLS. `hermes mcp test miautrix_itflow` va a fallar la validación mientras la raíz Origin no esté confiada en ese equipo: ese fallo es el comportamiento correcto, no un error de configuración. Si un equipo no pertenece a `MCP_ALLOWED_SOURCES`, el servidor lo rechaza incluso con token válido. Referencia: [Hermes Agent MCP](https://hermesagent.com/docs/user-guide/features/mcp) y [referencia de configuración](https://hermesagent.com/docs/reference/mcp-config-reference).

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

> **No confíe solo en el código de salida del `upgrade`: ejecute `status` después, siempre.**
> `status` consulta el estado real; el resumen del `upgrade` puede citar una muestra anterior.
>
> Lo que está medido hoy, con el instalador de la ronda 10:
>
> | | |
> |---|---|
> | Interrupción del oyente en un upgrade nominal | **1,80 s**, sondas de 100 ms |
> | Ciclos de upgrade y rollback con la unidad activa al final | 20 de 20 |
> | Defecto abierto | al **repetir el mismo bundle**, el resumen puede anunciar `servicio=detenido` con el servicio en realidad activo y sirviendo (ERR-041) |
>
> Ese defecto abierto es un mensaje equivocado, no una caída: el servicio sigue arriba. Si lo
> ve, confirme con `status`, que sí dice la verdad. Un `start` de más no hace daño.
>
> Antecedente, ya corregido y conservado aquí porque explica por qué existe esta advertencia:
> hasta la ronda 9 el `upgrade` podía devolver 0 dejando **realmente** detenido un servicio que
> estaba activo (ERR-040), y hasta la ronda 10 una reversión podía podar la generación TLS que
> acababa de restaurar (ERR-039). Los dos están cerrados y verificados.

> **Desde 1.5 no hay rollback, y el instalador lo impide.** Un `rollback` cuya versión de destino
> sea anterior a 1.5 se **rechaza** con un mensaje que lo explica, porque 1.0.x no entiende la base
> que 1.5 deja. El respaldo previo al `upgrade` se sigue tomando, y sirve para análisis forense y
> para reconstruir a mano, no para volver con un comando. **La red de seguridad real de 1.5 es la
> snapshot de Proxmox antes del upgrade, más emitir tokens nuevos.** Los comandos de abajo siguen
> siendo válidos entre versiones 1.5 en adelante.

Para volver a la versión anterior:

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py rollback --preview
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py rollback --yes
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py status
```

`rollback --preview` es de solo lectura: muestra la versión destino y si cambiaría el esquema. Revise esa salida; si requiere restaurar el esquema, el rollback real explica qué operaciones se perderán. Repita con `--yes` solo si acepta restaurar la base de esa versión y perder las operaciones/auditoría y claves de duplicado posteriores. Conserve la copia de la base actual para conciliación manual. Si falla la recuperación del release o de la DB, el error indica qué estado quedó y el siguiente comando; no borre copias.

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

Sustituya `BACKUP_NAME` y `BACKUP_SHA256` por valores exactos; no pegue literalmente los marcadores. `integrity` debe imprimir `{"integrity": "ok"}`. Si falla, deje el servicio detenido y conserve ambas copias. La restauración olvida operaciones y claves de duplicado posteriores al backup.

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

### Si una rotación TLS se interrumpe y el servicio queda sin clave

Síntoma: `configure-public-tls` devolvió 1, el servicio no arranca, y `status` no muestra un par
TLS utilizable. Causa conocida: una interrupción durante la limpieza posterior a la confirmación
puede dejar la generación confirmada eliminada (ERR-035).

Recuperación: vuelva a ejecutar el mismo comando con los dos PEM del certificado de origen.

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py configure-public-tls --bind 10.11.1.30 --allowed-sources 172.16.101.31,10.11.1.91 --cert /root/mcp-origin-fullchain.pem --key /root/mcp-origin-key.pem
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py start
```

Esto reconstruye una generación completa desde los PEM originales. No hay pérdida de datos: el
certificado y la clave los tiene usted en el vault, y la base de auditoría no se toca.

### `start` devuelve 1 aunque el servicio esté sano

Si existe el registro de una operación interrumpida, `start` se niega antes de comprobar salud,
incluso con la unidad activa y `/healthz` respondiendo (ERR-038). No es un fallo del servicio:
revise `status`, resuelva la operación pendiente repitiendo **su** comando —no `start`— y, si ya
revisó el estado, use `clear-interrupted`.


Si una operación queda `unknown`, no la repita ni cambie `operation_id`. Use la lectura MCP disponible (`get_project`, `get_ticket` con `include_notes=true`, `list_tasks`, `get_approval_status`, `list_documents`) para buscar el `MCP-REF` de la auditoría local en la entidad ITFlow. Las tareas se buscan por nombre exacto; las respuestas internas se leen con `get_ticket` y `include_notes=true`. Si no se puede confirmar, deje el caso para conciliación humana: ausencia de referencia no demuestra que el POST no se aplicó. No ejecute SQL en ITFlow ni invente comandos CLI.

### Pruebas pendientes en servidor real

Instalado y verificado en el LXC 10.11.1.30 el 2026-12-12. Lo medido ahi:

| Comprobacion | Resultado |
|---|---|
| `preflight`, namespaces de systemd en LXC no privilegiado | pasa, sin 226/NAMESPACE |
| Aislamiento | `verified in service namespace` |
| Oyente | solo `10.11.1.30:8765`, nunca `0.0.0.0` ni `::` |
| TLS desde cliente con la raiz Origin por proceso | `/healthz` 200 |
| Sin token desde origen permitido | 401 |
| Con token valido desde origen no permitido | 403 |
| `itflow_health` por MCP | `itflow_available: true`, los seis endpoints de lectura disponibles |
| `list_clients` por MCP con el token real (2026-12-12, tras ampliar el alcance al cliente 1) | `ok: true`, un elemento: `client_id: 1`, «Miautrix.tech» |
| `upgrade` a 1.0.1 (2026-12-12) | código 0, `release-069568e86ed9af86`, servicio activo y sano; la sesión de Claude Code **no se cortó** |
| `itflow_health` en 1.0.1 | `mcp_version: 1.0.1`, `reads_authorized: true`, `effective_client_ids: [0, 1]` |
| Rotación del token de `codex-reader` (2026-12-12) | el nuevo da 200, el anterior 401; el de `claude-reader` intacto |
| Herramientas expuestas | 26 |
| Reinicio de la unidad | vuelve activa y responde 200 |
| `upgrade` a 1.8.0 (2026-12-14) | código 0, `release-bd5ef4a862360f48`, `status` con servicio activo, `health=healthy` y aislamiento verificado |
| `itflow_health` en 1.8.0 | `mcp_version: 1.8.0`, `itflow_available: true`, los seis endpoints de lectura disponibles |
| `get_project_wbs` en producción (2026-12-14) | proyecto 1: 4 fases más el grupo sin fase, 15 tickets, 5 tareas, `complete: true`, sin incoherencias ni advertencias |
| Procedencia del artefacto 1.8.0 | el wheel del bundle coincide byte a byte con `704312c`, la punta de `release/1.8.0`, hoy etiquetada `v1.8.0` |

Sigue sin probarse ahi: la escritura productiva, el rollback en este LXC, la interaccion real con Claude Code y Codex, y A01-A18 del checklist de UAT. Hermes queda fuera por D-24.

## 14. Después de migrar a 1.5: dónde vive cada valor

El `upgrade` a 1.5 importa la configuración a SQLite **siempre**, incluso con el panel apagado
(`MCP_GUI_ENABLED=false`), por D-35. Después de esa importación dos variables de `server.env`
**dejan de tener efecto**, y el servidor no avisa en tiempo de ejecución:

| Variable | Antes de migrar | Después de migrar |
|---|---|---|
| `ITFLOW_BASE_URL` | manda el fichero | manda la base (`mcp_settings`), por D-40 |
| `ITFLOW_HOST_HEADER` | manda el fichero | manda la base (`mcp_settings`), por D-40 |
| `ITFLOW_API_KEY_FILE` | manda el fichero | manda la base (`mcp_secrets`), cifrada |
| `MCP_READ_ONLY` | manda el fichero | **sigue mandando el fichero**: es el techo, y lo guardado solo puede ser un subconjunto |
| Allowlists de clientes y proyectos | ídem | ídem |
| `MCP_ALLOWED_SOURCES` (en `network.env`) | ídem | ídem |
| `MCP_SECRET_KEY` | — | en el entorno, **nunca** en la base |

**Por qué importa:** quien depure un reapuntado fallido va a editar `server.env`, reiniciar, y ver
que nada cambia. Para que esa tarde no ocurra, el instalador **anota esas dos líneas al migrar** en
vez de dejarlas con aspecto de activas, y no las borra, porque la semilla de arranque las necesita.

**Cómo comprobarlo sin entrar a la base:** `itflow_health` informa de la fuente activa de la key, de
la dirección y del `Host`. Si dice `mcp_settings`, el fichero ya no manda.

Y un detalle que el runbook antes no decía: la configuración de red **no está en `server.env`**. Vive
en `/etc/miautrix-itflow-mcp/network.env`, que la unidad carga después y que por tanto gana. Validar
solo `server.env` valida una configuración que el servicio no usa.

### Encender el panel

Dos variables, no una. `MCP_GUI_ENABLED=true` abre las rutas, pero el panel **sigue siendo
inusable** si `MCP_ALLOWED_ORIGINS` esta vacia: un navegador siempre manda `Origin` en un POST, el
middleware rechaza con 403 cualquier origen que no este en la lista, y el `login` exige ademas que
la lista no este vacia. El sintoma es «Sign-in failed» con la contrasena correcta (ERR-063).

```
MCP_GUI_ENABLED=true
MCP_ALLOWED_ORIGINS=https://<el host del panel>:<puerto>
```

Luego `check`, `systemctl restart` y `status`, como cualquier cambio de configuracion. Para
comprobar que quedo bien sin usar la contrasena real: un `POST /login` con el origen correcto y una
contrasena deliberadamente mala debe dar **401** y dejar una fila `admin.login_failed` en
`admin_audit`; el mismo POST desde otro origen debe dar **403**. Si la mala contrasena da 403, el
origen todavia no esta bien.

**Consecuencia que conviene saber:** esa lista es la misma que usa la puerta del MCP, no hay una
lista aparte para el panel. Anadir el origen del panel tambien lo admite en `/mcp`, donde de todos
modos sigue haciendo falta un token Bearer.

### Crear el primer administrador del panel

**El servicio tiene que estar detenido.** La base lleva un `flock` exclusivo durante toda la vida del
proceso, asi que con el servicio activo `admin-create` falla con «Administrator could not be created
safely» (ERR-062). La secuencia completa, en una sola sesion de SSH:

```bash
sudo systemctl stop miautrix-itflow-mcp.service
sudo python3 -I /opt/miautrix-itflow-mcp/current/mcp_deploy.py admin-create <usuario> <correo>
sudo systemctl start miautrix-itflow-mcp.service
sudo python3 -I /opt/miautrix-itflow-mcp/current/mcp_deploy.py status
```

Pide la contrasena dos veces por terminal. **Minimo 16 caracteres**, y las dos entradas tienen que
coincidir exactamente; si no, responde «Administrator could not be created: invalid input» sin decir
cual de las dos cosas fallo (ERR-061). No la acepta por argumento, no la imprime y no queda en el
historial del shell. Durante esos segundos el MCP no responde: Claude Code y Codex veran la conexion
caida y se recuperan solos al arrancar.

Los cambios de contrasena posteriores si se hacen desde el panel. Solo el primero necesita SSH.

### Lo que sigue exigiendo SSH, y no se hace desde el panel

TLS, puerto, dirección de escucha, `MCP_SECRET_KEY` y la creación del primer administrador
(`admin-create`). El panel **no crea administradores** (D-60) y **no reinicia el servicio**: recarga
en caliente, porque dar a un panel la capacidad de reiniciar una unidad de systemd convierte un panel
comprometido en ejecución de comandos como root.

## 15. Observabilidad y diagnóstico (1.12)

**Dónde:** LXC para el registro y el paquete por consola; el panel para métricas, exportación y
el paquete en pantalla.

### Registro estructurado

> **Solo desde 1.12.** `MCP_LOG_FORMAT` es una variable nueva, y una variable `MCP_*` desconocida
> **impide arrancar** a propósito, para que una errata no pase inadvertida. Ponerla en el
> `server.env` de un servidor que corre 1.8.0 deja el servicio sin arrancar. Instale 1.12 primero y
> compruebe la versión con `itflow_health` antes de tocar el archivo.

El formato por defecto sigue siendo texto. Para una línea JSON por llamada:

```bash
sudoedit /etc/miautrix-itflow-mcp/server.env   # MCP_LOG_FORMAT=json
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py check
sudo systemctl restart miautrix-itflow-mcp.service
sudo journalctl -u miautrix-itflow-mcp.service -n 20 --no-pager
```

**Debe aparecer:** una línea por llamada con `event`, `identity`, `tool`, `outcome`,
`duration_ms` y los identificadores de alcance. **Nunca** el contenido de un ticket, un payload,
un mensaje de error del servidor remoto ni un token: una línea solo puede llevar los campos de la
lista blanca de `observability.py`, y un campo que no está en ella se descarta en vez de
recortarse. Si ve algo de eso en el registro, deténgase y repórtelo: es un defecto, no una
configuración.

`MCP_LOG_FORMAT` con un valor desconocido **no impide arrancar**: cae a texto, y `check` denuncia
la errata. Es a propósito; el registro es lo que explica un arranque fallido.

### Paquete de diagnóstico sin secretos

Para entregárselo a otra persona sin mandarle capturas:

```bash
sudo sh -c 'set -a; . /etc/miautrix-itflow-mcp/server.env; set +a;   /opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp diagnostics'   > /tmp/mcp-diagnostics.json
```

El `.` del archivo y no `env $(... | xargs)`: ese segundo camino pone cada valor en la línea de
órdenes, donde cualquiera con `ps` lo lee. `server.env` puede contener `MCP_SECRET_KEY`.

**Debe aparecer:** versiones, direcciones, interruptores, el estado de la base y la forma de cada
identidad. Un secreto configurado se reporta como `..._configured: true` y **nunca** como valor,
prefijo ni longitud. Revise el archivo antes de enviarlo de todas formas; esa revisión cuesta diez
segundos y es la última barrera.

Funciona **sin panel, sin oyente HTTP y sin cuenta de administrador**, que es la situación en la
que suele hacer falta. La base se abre en solo lectura. Si la base es justo lo que está roto, el
paquete se construye igual con esos campos en `null`.

**Si la configuración no carga, el paquete sale igual.** Es uno de los motivos principales para
querer uno. En ese caso la salida es **2** —la configuración de verdad está rota y un script tiene
que verlo— pero el paquete va a `stdout` y el motivo a `stderr`, así que la redirección de arriba
produce un archivo útil también entonces, con la mitad de configuración en `null`. Cualquier otro
subcomando sí se niega, porque cualquier otro necesita la configuración para hacer algo.

El panel sirve el mismo contenido en `GET /api/diagnostics`, y `?download=1` lo baja como archivo.

### Métricas y exportación de auditoría, en el panel

| Qué | Dónde | Qué debe aparecer |
|---|---|---|
| Métricas | sección «Metrics» | Llamadas, fallos, p95 y máximo por herramienta, por agente y por código de error, en la ventana elegida |
| Exportación | sección «Audit» → «Export» | CSV o JSON lines con las columnas de la rejilla; la descarga queda registrada en la auditoría administrativa con su número de filas |

Las métricas **se cuentan de la propia auditoría**, no de un contador aparte: un número de esa
pantalla y una fila de la rejilla no pueden discrepar. Eso implica que las métricas duran lo que la
retención de auditoría —400 días— y ni un día más. La exportación es cómo una auditoría sobrevive a
esa barrida: guárdela donde guarda los respaldos, porque lleva quién hizo qué y cuándo.
