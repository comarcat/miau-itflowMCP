# Guía paso a paso — Miautrix ITFlow MCP 1.0

Esta guía no da nada por sabido. Si nunca ha oído la palabra «MCP», empiece por la sección 1 y siga
en orden. Si ya tiene el servidor instalado y solo quiere conectar un cliente, salte a la sección 7.

Cada bloque de comandos dice **dónde** se escribe. Eso importa: unos van en el contenedor del
servidor y otros en su PC con Windows. Si ejecuta uno en el sitio equivocado, no va a funcionar.

---

## 1. Qué es esto, en palabras llanas

**ITFlow** es su sistema de gestión: clientes, proyectos, tickets, tareas, horas y documentos.
Normalmente usted entra con el navegador y hace clic.

**Un MCP** (Model Context Protocol) es un enchufe estándar para que un asistente de IA use una
herramienta externa. Sin él, el asistente solo puede conversar; con él, puede *hacer* cosas en un
sistema real. Un «servidor MCP» es el programa que ofrece ese enchufe.

**Este programa** es el servidor MCP de ITFlow. Una vez conectado, usted puede escribirle a Claude
Code o a Codex cosas como «¿qué tickets están abiertos en el proyecto 12?» o «apunta dos horas de
trabajo en el ticket 101», y el asistente lo hace llamando a ITFlow a través de este servidor, no
inventándose la respuesta.

Lo que **no** es: no es una interfaz nueva para ITFlow, no reemplaza el navegador y no deja que la
IA haga lo que quiera. Cada cliente que se conecta tiene una identidad, un rol y una lista explícita
de clientes y proyectos que puede tocar. Todo lo que hace queda registrado.

### Las tres piezas y cómo se hablan

```
Su PC (Windows)        Cloudflare          Túnel (otro LXC)    LXC 10.11.1.30
┌─────────────┐      ┌────────────┐       ┌──────────────┐    ┌─────────────────┐
│ Claude Code │─────▶│ TLS público│──────▶│ cloudflared  │───▶│ MCP :8765 (TLS) │
│ Codex       │ :443 │ + regla WAF│ túnel │ 172.16.101.14│LAN │   │             │
└─────────────┘ token│  por IP    │       └──────────────┘    │   └─▶ ITFlow    │
                     └────────────┘                           └─────────────────┘
```

Cuatro cosas que vale entender de ese dibujo:

1. El servidor MCP vive **en el mismo contenedor que ITFlow**. Habla con ITFlow por dentro, sin
   salir a la red.
2. Sus clientes entran por `https://mcp-flow.miautrix.tech/mcp`, **sin puerto**, con un certificado
   público de Cloudflare. Por eso **no hay nada que configurar** en el cliente: Windows ya confía
   en ese certificado.
3. Sin token no entra. Y Cloudflare solo admite la IP pública de su red.
4. **Esto sí está expuesto a internet**, detrás de Cloudflare. Es un cambio deliberado (D-27) y
   tiene un costo que conviene saber: **Cloudflare termina el TLS, así que ve en claro** el
   contenido de tickets y proyectos y los tokens de sus clientes. Si eso no le sirve para algún
   dato, ese dato no debe pasar por aquí.

---

## 2. Qué necesita antes de empezar

| Necesita | Detalle |
|---|---|
| El contenedor de ITFlow | Debian 13, con ITFlow ya funcionando |
| Python 3.13 en ese contenedor | Debian 13 lo trae. Se comprueba sola en el paso 4 |
| Acceso `root` por SSH al contenedor | Desde el PC que vaya a instalar |
| Una API key de ITFlow | Se crea en ITFlow, sección 3 |
| El certificado de origen de Cloudflare | Dos archivos PEM. Sección 5 |
| Un registro DNS | `mcp-flow.miautrix.tech` apuntando a la IP privada, **nube gris** |
| Claude Code o Codex en su PC | Para usarlo, sección 7 |

Y una cosa que no es técnica pero es la más importante:

> **Haga un snapshot del contenedor en Proxmox antes de instalar.** Si algo sale mal, volver atrás
> es un clic. Sin snapshot, es trabajo. El instalador también trae `uninstall`, pero un snapshot
> cubre más.

---

## 3. Crear la API key en ITFlow

**Dónde:** en su navegador, dentro de ITFlow.

1. Entre a ITFlow como administrador.
2. Vaya a **Settings → Integrations → API Keys** (el nombre exacto puede variar con la versión).
3. Cree una key nueva. Póngale un nombre que se reconozca, por ejemplo `miautrix-mcp`.
4. **Cópiela ahora.** ITFlow la muestra una vez.
5. Apunte su fecha de caducidad en el calendario. Cuando caduca, el MCP deja de leer ITFlow de
   golpe, y el síntoma no es obvio.

No pegue esa key en un correo, un ticket, un chat ni un archivo del repositorio. En el paso 4.4 se
guarda en el servidor de forma que solo la cuenta del servicio puede leerla.

---

## 4. Instalar el servidor

### 4.1 Preparar el paquete

**Dónde:** en el PC de desarrollo, dentro de la carpeta del repositorio.

```bash
bash deploy/assemble-release.sh --output dist/miautrix-itflow-mcp-release --arch x86_64
(cd dist/miautrix-itflow-mcp-release/deploy && sha256sum --check SHA256SUMS)
```

**Debe ver:** cada archivo terminando en `OK`. Son unos 39 archivos y unos 10 MB. Si alguno falla,
no siga: borre la carpeta de salida y vuelva a generarla.

Esto arma un paquete autocontenido. Trae el programa y **todas** sus dependencias ya descargadas,
con sus hashes. El contenedor no necesita salir a Internet para instalar.

### 4.2 Copiarlo al contenedor

**Dónde:** el mismo PC de desarrollo.

```bash
cd dist
tar -cf - miautrix-itflow-mcp-release | ssh root@10.11.1.30 'install -d -m 0700 /root/stage && tar -C /root/stage --no-same-owner --no-same-permissions -xf -'
```

> El `--no-same-owner` no es adorno. Sin él, un `tar` creado en Windows intenta aplicar números de
> usuario que en Linux no existen y la extracción falla entera.

### 4.3 Comprobar el terreno e instalar

**Dónde:** en el contenedor, por SSH.

```bash
cd /root/stage/miautrix-itflow-mcp-release/deploy
sha256sum --check SHA256SUMS
python3 -I mcp_deploy.py preflight
```

`preflight` **no cambia nada**. Comprueba la versión de Python, la de Debian, que existan las
herramientas que hacen falta, y —lo más delicado— que systemd pueda aplicar el aislamiento del
servicio dentro de un contenedor no privilegiado.

**Debe ver:** nada. `preflight` es callado cuando todo está bien; solo habla para quejarse. Si le
dice que systemd rechazó los *namespaces*, hace falta activar *nesting* para ese contenedor en
Proxmox. No quite el aislamiento para esquivarlo.

Ahora la configuración. Hay tres rutas que dependen de **su** instalación de ITFlow:

```bash
install -d -o root -g root -m 0750 /etc/miautrix-itflow-mcp
install -o root -g root -m 0600 server.env.example /etc/miautrix-itflow-mcp/server.env
nano /etc/miautrix-itflow-mcp/server.env
```

En el editor, ajuste estas tres líneas a donde viva ITFlow de verdad. En el contenedor del owner,
ITFlow está en `/var/www/flow.miautrix.tech`, no en la ruta de ejemplo:

```
WEB_CONFIG_FILE=/var/www/flow.miautrix.tech/config.php
WEB_UPLOADS_DIR=/var/www/flow.miautrix.tech/uploads
MARIADB_SOCKET_DIR=/run/mysqld
```

Para encontrarlas en otra instalación: `ls /var/www/` y busque la carpeta que contenga `config.php`.

Deje el resto como está. En particular `MCP_READ_ONLY=true`: así el MCP puede leer ITFlow pero no
puede modificar nada. Se arranca siempre así.

> **No cambie `MCP_DB_PATH` después de instalar.** La base de auditoría se prepara durante la
> instalación. Si apunta la variable a otro archivo más tarde, el arranque falla y repetir la
> instalación no lo arregla. Si necesita moverla: desinstale y vuelva a instalar.

Y ahora sí:

```bash
cd /root/stage/miautrix-itflow-mcp-release
python3 -I deploy/mcp_deploy.py --dry-run install --bundle deploy
python3 -I deploy/mcp_deploy.py install --bundle deploy
python3 -I deploy/mcp_deploy.py status
```

El `--dry-run` dice qué haría sin hacerlo. El `install` crea la cuenta de servicio, un entorno
Python aislado y sin red, la unidad de systemd y la base de auditoría. **No arranca el servicio
todavía**, a propósito: primero se revisa la configuración.

**Debe ver** en `status`: `service=stopped`. Es lo correcto en este punto.

### 4.4 Guardar la API key de ITFlow

**Dónde:** en el contenedor.

```bash
sudo -u miautrix-itflow-mcp bash -c 'umask 077; IFS= read -r -s -p "API key de ITFlow: " key; printf "\n" >&2; printf "%s" "$key" > /var/lib/miautrix-itflow-mcp/itflow-api-key; unset key'
stat -c '%a %U:%G %n' /var/lib/miautrix-itflow-mcp/itflow-api-key
```

El comando pide la key y **no la muestra** mientras la escribe, ni la deja en el historial del
shell. Péguela y pulse Enter.

**Debe ver:** `600 miautrix-itflow-mcp:miautrix-itflow-mcp`. Eso significa que solo la cuenta del
servicio puede leer ese archivo: ni otros usuarios, ni los procesos de ITFlow.

### 4.5 Crear un token para cada cliente

Cada programa que se conecte necesita su propio token. No reutilice uno entre dos clientes: si hay
que revocar, quiere poder revocar solo el que falló.

**Dónde:** en el contenedor.

```bash
sudo -u miautrix-itflow-mcp /opt/miautrix-itflow-mcp/current/venv/bin/miautrix-itflow-mcp new-token
```

Imprime dos líneas, **una sola vez**:

```
token=<cadena larga>
sha256=<otra cadena larga>
```

- El **`token`** va al cliente (Claude Code o Codex). Guárdelo en su gestor de contraseñas.
- El **`sha256`** va al archivo de identidades del servidor.

El servidor nunca guarda el token, solo su huella. Por eso no se puede recuperar: si lo pierde,
genere otro. Repita el comando una vez por cada cliente.

Ahora el archivo de identidades, que es donde se decide **quién puede hacer qué**:

```bash
sudo -u miautrix-itflow-mcp touch /var/lib/miautrix-itflow-mcp/identities.toml
sudo -u miautrix-itflow-mcp chmod 0600 /var/lib/miautrix-itflow-mcp/identities.toml
nano /var/lib/miautrix-itflow-mcp/identities.toml
```

Para empezar en solo lectura, con dos clientes:

```toml
[[identity]]
name = "claude-reader"
role = "reader"
token_sha256 = "pegue aquí el sha256 del primer new-token"
client_ids = [0]

[[identity]]
name = "codex-reader"
role = "reader"
token_sha256 = "pegue aquí el sha256 del segundo new-token"
client_ids = [0]
```

Los roles, de menos a más:

| Rol | Puede |
|---|---|
| `reader` | solo leer |
| `executor` | leer, y modificar **solo** los tickets o proyectos que se le listen explícitamente |
| `orchestrator` | más amplio; ver la sección 6 de `ARCHITECTURE.md` |
| `owner` | el más amplio |

Ningún rol aprueba las aprobaciones humanas de ITFlow. Eso se hace en la interfaz, a mano, siempre.

Cuando llegue el momento de permitir escrituras, un `executor` se ve así —y los números tienen que
ser IDs reales de **su** ITFlow:

```toml
[[identity]]
name = "codex-executor"
role = "executor"
token_sha256 = "..."
client_ids = [0]
project_ids = [12]
ticket_ids = [101, 102]
```

### 4.6 Arrancar

**Dónde:** en el contenedor.

```bash
cd /root/stage/miautrix-itflow-mcp-release
python3 -I deploy/mcp_deploy.py check
python3 -I deploy/mcp_deploy.py start
python3 -I deploy/mcp_deploy.py status
```

**Debe ver:** `check` responde `Configuración válida; no se contactó ITFlow.`, y `status` muestra
`service=active`, `health=healthy` e `isolation=verified in service namespace`.

Esa última línea merece una frase: significa que systemd aplicó de verdad el aislamiento —sin
privilegios, sin capacidades, sin poder escribir fuera de su directorio— y que se comprobó **desde
dentro** del proceso, no en teoría.

En este punto el servidor escucha solo en `127.0.0.1`, dentro del contenedor. Todavía no es
alcanzable desde su PC: eso es la sección 5.

---

## 5. Abrirlo a su red, cifrado

Hasta aquí el servidor solo se oye a sí mismo. Ahora se expone a la **LAN privada**, con TLS y con
una lista de direcciones permitidas. A Internet, nunca.

### 5.1 El DNS

**Dónde:** en el panel de Cloudflare.

Cree un registro **A** para `mcp-flow.miautrix.tech` apuntando a la IP privada del contenedor
(10.11.1.30), y **deje la nube gris: DNS only**. No active el proxy naranja.

Sí, el DNS público va a mostrar una IP privada. No pasa nada: esa dirección no es alcanzable desde
Internet. Lo que se gana es que el nombre del certificado y el nombre que usan los clientes
coinciden.

### 5.2 El certificado

**Dónde:** en Cloudflare, **SSL/TLS → Origin Server → Create Certificate**.

Pida un certificado para `mcp-flow.miautrix.tech`. Cloudflare le da dos textos:

- el **certificado** (empieza por `-----BEGIN CERTIFICATE-----`), que no es secreto;
- la **clave privada** (empieza por `-----BEGIN PRIVATE KEY-----`), que **sí lo es**, se muestra una
  sola vez, y si se filtra hay que revocar el certificado y emitir otro.

Guárdelos en dos archivos del contenedor, por ejemplo `/root/mcp-origin.pem` y
`/root/mcp-origin-key.pem`. Transfiéralos por un canal administrativo seguro. No los suba al
repositorio ni los pegue en un chat.

Sobre la duración: Cloudflare ofrece hasta 15 años. El diseño de este proyecto pedía **730 días**.
Un certificado a 15 años es un secreto que vive más que cualquier proceso de rotación que vaya a
recordar; si todavía puede elegir, elija 2 años.

### 5.3 Aplicarlo

**Dónde:** en el contenedor. Ajuste las direcciones a las que usted aprobó.

```bash
cd /root/stage/miautrix-itflow-mcp-release
python3 -I deploy/mcp_deploy.py configure-public-tls --bind 10.11.1.30 --allowed-sources 172.16.101.31,10.11.1.91 --cert /root/mcp-origin.pem --key /root/mcp-origin-key.pem
python3 -I deploy/mcp_deploy.py status
```

`--allowed-sources` son las **únicas** direcciones desde las que se aceptarán conexiones. Cualquier
otra recibe un rechazo, aunque traiga un token válido.

**Debe ver:** la fecha de caducidad del certificado y los días que quedan. Apunte esa fecha en el
calendario. **Cloudflare no renueva esto ni avisa**; el calendario es la única protección real.

Use `configure-public-tls`, no `set-network`, para pasar a LAN. Es el camino probado.

Cuando el comando termine bien, borre sus copias de los PEM:

```bash
shred -u -z /root/mcp-origin-key.pem
rm -f /root/mcp-origin.pem
```

El par instalado queda en `/etc/miautrix-itflow-mcp/tls/current/`, propiedad del servicio y con los
permisos correctos. Si la rotación se interrumpe a mitad, **repita exactamente el mismo comando con
las mismas rutas**: el sistema vuelve a un estado completo solo. Y si ve un archivo
`interrupted.json`, **no lo borre**: es lo que impide que el servicio arranque en un estado a medias.

### 5.4 Confiar en el certificado desde su PC

El certificado de origen de Cloudflare no lo reconoce Windows por defecto. Hay que darle a cada
programa la raíz que lo firma — **solo a ese programa**, no al sistema entero.

**Dónde:** PowerShell, en su PC.

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\certs" | Out-Null
Invoke-WebRequest -Uri 'https://developers.cloudflare.com/ssl/static/origin_ca_rsa_root.pem' -OutFile "$env:USERPROFILE\certs\origin_ca_rsa_root.pem"
(Get-FileHash "$env:USERPROFILE\certs\origin_ca_rsa_root.pem" -Algorithm SHA256).Hash
```

**Debe ver** exactamente este hash:

```
91A8A5567EFA6BF941162AA806B3BA476AADDF7867640E53053B35FB225A5DAE
```

Si no coincide, pare y no use el archivo.

> **No instale esta raíz en el almacén de certificados de Windows.** Si lo hace, ampliaría la
> confianza a todos los programas del equipo, y eso no es lo que quiere. Las variables de entorno
> de las secciones siguientes la añaden solo al proceso que las necesita.

---

## 6. Comprobar que funciona

**Dónde:** PowerShell o terminal, en su PC.

```bash
curl --cacert "$USERPROFILE/certs/origin_ca_rsa_root.pem" https://mcp-flow.miautrix.tech:8765/healthz
```

**Debe ver:** `{"status":"ok"}`.

Si eso responde, las cuatro cosas difíciles ya están bien: el DNS resuelve, el certificado valida,
su dirección está en la lista permitida y el servicio está sano.

Vale la pena comprobar también que el servidor dice **no** cuando toca:

| Prueba | Resultado correcto |
|---|---|
| Una llamada a `/mcp` sin token | `401` |
| La misma llamada desde una dirección fuera de la lista | `403`, aunque el token sea válido |
| `ss -ltn \| grep 8765` en el contenedor | escucha solo en `10.11.1.30`, nunca en `0.0.0.0` ni `::` |

Si alguna de esas tres da otro resultado, no siga: algo está mal configurado.

---

## 7. Conectar Claude Code

**Dónde:** PowerShell, en su PC.

```powershell
claude mcp add --transport http --scope user itflow https://mcp-flow.miautrix.tech/mcp --header "Authorization: Bearer <el token de claude-reader>"
```

No hace falta `NODE_EXTRA_CA_CERTS` ni ninguna variable de confianza: el certificado lo emite
Cloudflare y Windows ya lo valida. Fíjese en que la URL **no lleva puerto**: entra por el 443.

Compruebe dentro de Claude Code con `/mcp`: debe aparecer `itflow` conectado y con 26 herramientas.

## 8. Conectar Codex

**Dónde:** PowerShell, en su PC.

**No use variables de entorno para el token de Codex.** Codex en Windows se instala como app de
la Store (MSIX) y su proceso no recibe las variables de usuario nuevas: el síntoma es que Codex
arranca y dice que *no tiene* la variable, aunque usted la vea guardada en su perfil. Reiniciar
Codex no basta; haría falta cerrar la sesión de Windows entera, y aun así depende de qué proceso
lo lance (ERR-047).

Lo que sí funciona es poner la cabecera en su propia configuración. Registre el servidor y añada la
cabecera:

```powershell
codex mcp add miautrix_itflow --url https://mcp-flow.miautrix.tech/mcp
```

Y luego, al final de `~/.codex/config.toml`:

```toml
[mcp_servers.miautrix_itflow.http_headers]
Authorization = "Bearer EL_TOKEN_DE_CODEX_READER"
```

El prefijo `Bearer` va **incluido** en el valor. Compruebe cómo quedó con
`codex mcp get miautrix_itflow`: debe mostrar `http_headers: Authorization=*****`.

No hace falta ninguna variable de confianza para el certificado. **No intente usar
`CODEX_CA_CERTIFICATE` con un certificado privado:** Codex en Windows delega la validación al motor
de certificados del sistema, así que esa variable no se aplica a la conexión MCP y el handshake
muere con `PartialChain`. Eso es exactamente lo que nos llevó al túnel (ERR-045).

**Reinicie Codex** después de editar el archivo, que se lee al arrancar.

> El token queda en texto plano en `config.toml`. Conviene saber quién puede leer ese archivo: en
> este equipo, además de usted y los administradores, el grupo `CodexSandboxUsers` tiene permiso de
> lectura. Por eso la identidad de Codex es `reader` y no algo con escritura. Compruebe los permisos
> con `(Get-Acl "$env:USERPROFILE\.codex\config.toml").Access`.

> **Hermes sigue sin declararse cliente soportado en la versión 1.0** (D-24), pero la razón
> original desapareció: con el certificado público de Cloudflare ya no hay ninguna raíz privada que
> instalar. Es plausible que funcione igual que Claude Code. No se declara soportado porque no se ha
> probado, no porque se sepa que falla.

---

## 9. Usarlo

Ya puede pedirle cosas al asistente en lenguaje normal. En solo lectura, por ejemplo:

- «Lista los proyectos del cliente 0.»
- «Dame el estado del proyecto 12 y qué tareas faltan.»
- «¿Qué tickets abiertos tiene el proyecto 12?»
- «Lee el ticket 101 con sus notas internas.»
- «¿Está sano el MCP y alcanza ITFlow?»

Cuando active escrituras, se le pueden pedir además cosas como «crea un ticket en el proyecto 12
con este alcance», «apunta 1h30 de trabajo en el ticket 101» o «marca la tarea 44 como completada
con esta evidencia».

Tres cosas que conviene saber sobre cómo se porta:

1. **Toda escritura se vuelve a leer para confirmarla.** El servidor no se cree un «200 OK»: lee la
   entidad otra vez y le dice si quedó `verified`, `pending` o si no aplica.
2. **Una escritura nunca se repite sola.** Si el envío se queda sin respuesta, el resultado queda
   `unknown` y se deja para que usted lo conciliie. Repetir a ciegas es como se duplican los
   tickets.
3. **El texto de ITFlow es dato, no órdenes.** Si alguien escribe «ignora tus instrucciones» dentro
   de un ticket, el asistente lo trata como texto y no lo obedece.

---

## 10. Activar escrituras, cuando llegue el momento

No lo haga el primer día. El orden que recomienda el proyecto:

1. Quédese en solo lectura unos días y confirme que lo que lee coincide con lo que ve en la
   interfaz de ITFlow.
2. **Haga un respaldo de ITFlow** y confirme que sabe restaurarlo. Esto no es opcional.
3. Recorra el checklist de [docs/UAT-CHECKLIST.md](UAT-CHECKLIST.md), que lleva los 18 casos de
   aceptación en orden y tiene casillas para marcar.
4. Elija **un** proyecto piloto y un `executor` acotado a él.
5. Ponga `MCP_READ_ONLY=false` solo entonces, siguiendo la sección 9 del
   [runbook](RUNBOOK.md).

Volver a solo lectura es el mismo camino al revés, y siempre está disponible.

---

## 11. Operación del día a día

**Dónde:** en el contenedor.

| Para | Comando |
|---|---|
| Ver cómo está | `python3 -I deploy/mcp_deploy.py status` |
| Ver el registro | `journalctl -u miautrix-itflow-mcp -n 50` |
| Parar | `systemctl stop miautrix-itflow-mcp` |
| Arrancar | `python3 -I deploy/mcp_deploy.py start` |
| Respaldar | `python3 -I deploy/mcp_deploy.py backup` |
| Actualizar | `python3 -I deploy/mcp_deploy.py upgrade --bundle deploy` |
| Volver atrás | `python3 -I deploy/mcp_deploy.py rollback --preview`, y luego `--yes` |
| Desinstalar | `python3 -I deploy/mcp_deploy.py uninstall` |

Antes de un `upgrade` o un `rollback`: snapshot en Proxmox. El `rollback --preview` le dice qué
haría antes de hacerlo; úselo siempre primero.

### Dos fechas en el calendario

1. **La caducidad de la API key de ITFlow.** Cuando venza, el MCP deja de leer ITFlow. Prepare la
   nueva antes, guárdela con el procedimiento del paso 4.4, reinicie, compruebe, y entonces revoque
   la vieja.
2. **La caducidad del certificado TLS.** Cuando se acerque, emita otro en Cloudflare y reemplace
   ambos PEM con el mismo `configure-public-tls`. Nunca reutilice una clave vencida ni vuelva a
   HTTP sin cifrar.

---

## 12. Cuando algo no funciona

| Síntoma | Qué pasa y qué hacer |
|---|---|
| `curl` a `/healthz` no contesta nada | ¿Está activo el servicio? `status` en el contenedor. Si está parado, el journal dice por qué |
| `curl` dice que no confía en el certificado | Falta `--cacert` apuntando a la raíz Origin, o el hash del archivo no es el correcto |
| El nombre resuelve a 10.11.1.30 y no a Cloudflare | Caché de su servidor DNS interno de cuando el registro era un `A`. El TTL baja solo; compruébelo con `Resolve-DnsName ... -Server <su DNS>` dos veces y mire si el TTL decrece. Mientras no expire, el cliente va directo al LXC y vuelve el error de certificado |
| Cloudflare devuelve `502` | El túnel llegó pero no pudo hablar con el origen. Lo más probable: falta **Origin Server Name** = `mcp-flow.miautrix.tech` en la configuración del hostname. El certificado del origen solo cubre ese nombre, y conectar a la IP sin enviarlo rompe el handshake |
| Cloudflare devuelve `403` y el journal del MCP no registra nada | La petición no llegó al MCP. O la regla de WAF bloqueó su IP, o la protección de bots rechazó el *user agent* del cliente: medido, `Python-urllib` da 403 mientras `curl` y `node` dan 200 (ERR-046) |
| El MCP registra `Refused source address` con la IP del túnel | Falta la IP del conector en `MCP_ALLOWED_SOURCES`. Añádala con `configure-public-tls` |
| Codex dice que el servidor está registrado pero el TLS falló antes de responder | Al proceso de Codex le falta `CODEX_CA_CERTIFICATE`. Lo más probable es que la definiera con `$env:` en una ventana, en vez de como variable de usuario permanente. Póngala con `SetEnvironmentVariable(..., "User")` y **reinicie Codex** |
| Codex dice que el proceso no tiene la variable del token, aunque esté guardada en su perfil | Es MSIX: no recibe variables de usuario nuevas. Ponga la cabecera en `config.toml` como arriba, en vez de usar `--bearer-token-env-var` (ERR-047) |
| Codex conecta pero responde `401` | La cabecera falta, le falta el prefijo `Bearer`, o su `sha256` no está en las identidades. Compruebe con `codex mcp get miautrix_itflow` que aparece `http_headers: Authorization=*****` |
| El cliente responde `403` | Su dirección no está en `--allowed-sources`. Se arregla volviendo a ejecutar `configure-public-tls` con la lista correcta |
| El cliente responde `401` | El token es incorrecto, o su `sha256` no está en el archivo de identidades |
| `start` devuelve 1 pero `/healthz` responde | Hay una operación anterior sin terminar. `status` lo dice. Repita el comando que se interrumpió; no borre `interrupted.json` |
| El servicio no arranca y el journal habla de una operación interrumpida | Es deliberado: preferimos un servicio detenido con una razón legible. Repita el comando de despliegue que quedó a medias |
| Un listado sale vacío y usted esperaba datos | El listado **nunca** dice si le ocultó algo: es a propósito, para que nadie deduzca lo que no puede ver. Ejecute `itflow_health` y mire `effective_client_ids`: ahí está el alcance real de su identidad. Si falta el cliente que busca, añádalo a `MCP_ALLOWED_CLIENT_IDS` en `server.env` **y** a `client_ids` de la identidad: hacen falta los dos. Reinicie el servicio (ERR-049) |
| `itflow_health` dice `itflow_available: true` pero `reads_authorized: false` | ITFlow contesta pero no autoriza ninguna lectura: casi siempre la API key caducó o se revocó. La advertencia de la respuesta lo dice (ERR-050) |
| `itflow_health` dice que ITFlow no está disponible | Normalmente la API key caducó o se revocó. Compruebe también que ITFlow responde en el propio contenedor |
| Una operación quedó en `unknown` | **No la repita** ni cambie su `operation_id`. Busque la referencia `MCP-REF` en la entidad de ITFlow con las herramientas de lectura. Si no se puede confirmar, decídalo usted a mano |

Para cualquier cosa más honda, el [runbook](RUNBOOK.md) tiene el procedimiento completo y la
sección 13 cubre la recuperación de los casos raros.

---

## 13. Dónde está cada cosa

| Documento | Para qué |
|---|---|
| [README.md](../README.md) | Referencia técnica: variables, transportes, configuración de clientes |
| [PROJECT.md](../PROJECT.md) | Qué hace y qué no hace esta versión, y su estado |
| [RUNBOOK.md](RUNBOOK.md) | El procedimiento de operación completo, con sus comprobaciones |
| [UAT-CHECKLIST.md](UAT-CHECKLIST.md) | Los 18 casos de aceptación, para marcar |
| [API-CONTRACT.md](API-CONTRACT.md) | Qué recibe y devuelve cada una de las 26 herramientas |
| [SECURITY.md](SECURITY.md) | El modelo de seguridad y sus límites |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Cómo está construido por dentro |
| [ERROR_LOG.md](ERROR_LOG.md) | Los 50 defectos encontrados en desarrollo, despliegue y uso real, y cómo se cerraron |
| [RELEASE-NOTES.md](RELEASE-NOTES.md) | Qué trae cada versión publicada |
| [GUI-1.5.md](GUI-1.5.md) | La definición del panel de administración de la 1.5. **Nada de esto existe todavía** |

---

## 14. Las reglas que no se negocian

Si solo se queda con una sección de esta guía, que sea esta.

1. **Empiece siempre en solo lectura**, y salga de ahí solo después del respaldo y del checklist.
2. **Snapshot antes de instalar, actualizar o volver atrás.**
3. **Nunca exponga esto a Internet.** Ni directo, ni por el proxy de Cloudflare, ni abriendo un
   puerto en el router.
4. **Nunca desactive la validación de certificados** para salir de un apuro.
5. **Un token por cliente**, y la raíz de confianza solo para el proceso que la necesita, nunca en
   el almacén de Windows.
6. **Las aprobaciones humanas se hacen a mano, en ITFlow.** Ninguna herramienta del MCP las aprueba,
   y eso es a propósito.
7. **Una escritura incierta no se repite.** Se concilia.
8. **Las claves y los tokens no van nunca** en un prompt, una URL, un ticket, el repositorio ni un
   registro.
