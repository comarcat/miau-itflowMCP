# Solicitud de autorización para instalar (tarea 3.2)

Para el owner. Nada de esto se ejecuta hasta que usted escriba su autorización al final.

Actualizado: 2026-12-11

## Qué le estoy pidiendo

Instalar el MCP en el LXC `flow` (10.11.1.30), el mismo contenedor que sirve su ITFlow de
producción, **en modo solo lectura**, para que usted pueda empezar el UAT.

Hay dos alcances posibles y la diferencia importa:

| | Opción A — solo loopback | Opción B — publicado en la LAN |
|---|---|---|
| Qué expone | nada en la red; se accede por túnel SSH | `https://mcp-flow.miautrix.tech:8765` |
| Usa su certificado de origen | No | Sí |
| Casos de UAT que habilita | A01, A12 | A01, A12, LAN-1 a LAN-4 |
| Defectos abiertos que toca | **ninguno** | los tres altos de la revisión de la ronda 5 |
| Se puede hacer | **ahora** | cuando la ronda 6 pase su revisión |

**Recomiendo la opción A ahora y la B después.** Los tres defectos altos que quedan abiertos
viven todos en el camino del certificado TLS: un corte a mitad de la rotación puede dejar el
servicio del MCP caído tras un reinicio, y `uninstall` deja una copia de la clave privada en
disco. Ninguno toca ITFlow. Pero no hay razón para correr ese riesgo esta noche cuando la
opción A le habilita las pruebas que de todas formas van primero.

## Qué toca en su contenedor

**Paquetes que hay que instalar** (comprobado hoy por SSH de solo lectura: faltan los tres):

```
python3-venv   python3-pip   sqlite3
```

`curl`, `openssl` e `iproute2` ya están. No se instala nada más y no se actualiza nada que
ya esté.

**Archivos y directorios que se crean:**

| Ruta | Qué es |
|---|---|
| `/opt/miautrix-itflow-mcp/` | releases, el entorno virtual y el enlace `current` |
| `/etc/miautrix-itflow-mcp/` | `server.env`, `network.env`, `identities.toml`, la clave de API de ITFlow |
| `/var/lib/miautrix-itflow-mcp/` | la base SQLite de operaciones y sus respaldos |
| `/var/lib/miautrix-itflow-mcp-deploy/` | estado del instalador: cerrojo, punto de retorno, registro de interrupción |
| `/usr/local/lib/miautrix-itflow-mcp/check-isolation.py` | comprobación de aislamiento del servicio |
| `/etc/systemd/system/miautrix-itflow-mcp.service` | la unidad |
| usuario de sistema `miautrix-itflow-mcp` | sin shell, sin login |

**Qué NO se toca, y es deliberado:**

- ITFlow: ni su código, ni su base de datos, ni su configuración, ni su cron, ni Apache.
- MariaDB: el MCP **no** se conecta a la base de datos. Habla con ITFlow por su API HTTP.
- Ningún puerto nuevo abierto a la red en la opción A. El MCP escucha en `127.0.0.1:8765`.
- Club164+, Miau-TTS, Miau-Video y Windmill: fuera del alcance, no se tocan.
- Nada se escribe en ITFlow. `MCP_READ_ONLY=true` y las herramientas de mutación quedan
  rechazadas por la propia política, no solo por configuración.

## Consumo

El contenedor tiene 2 vCPU, 1,0 GiB de RAM y 8,9 GB libres. La instalación ocupa unos
200 MB entre el entorno virtual y las dependencias. El servicio en reposo usa decenas de
MB. El respaldo de la base ya se corrigió para no pasar de ~24 MB de pico.

## Cómo se deshace

```bash
sudo python3 -I /home/admin/miautrix-itflow-mcp-release/deploy/mcp_deploy.py uninstall --yes
```

Detiene y deshabilita el servicio, borra la unidad, `/opt/miautrix-itflow-mcp`, el usuario
de sistema y el material TLS. **Lo que deja a propósito:** `/etc/miautrix-itflow-mcp` y
`/var/lib/miautrix-itflow-mcp`, para que usted conserve la auditoría y las operaciones
registradas. Se borran a mano cuando usted decida.

Si algo sale mal antes de eso, su snapshot del contenedor es la salida completa. Ya lo tiene
tomado.

## Lo que usted ya hizo

- [x] Snapshot del contenedor
- [x] Registro A `mcp-flow.miautrix.tech` en modo DNS only
- [x] Certificado de origen de Cloudflare, emitido el 2026-12-11 — **solo hace falta para la
      opción B**

## Lo que falta antes de escribir en ITFlow

Esta instalación **no** habilita escrituras. Para eso hace falta, por separado:

1. Confirmar la decisión D-08 (el orden simulado → solo lectura → respaldo → escrituras
   limitadas al piloto). Sigue sin confirmar.
2. Respaldo de ITFlow terminado **y verificado como restaurable**.
3. El gate G5 del checklist de UAT, firmado por usted.

## Autorización

Escriba aquí su decisión. Sin esto no ejecuto nada.

```
Autorizo la instalación en modo solo lectura, opción B (publicada en la LAN)

Fecha: 2026-12-11        Owner: Cristobal Arboleda
```

Autorización recibida del owner por escrito en la sesión de trabajo del 2026-12-11.

**Condición que aplico yo, no el owner:** la opción B usa el camino del certificado TLS,
que es donde vivían los tres defectos altos de la revisión de la ronda 5. No ejecuto hasta
que la revisión de la ronda 6 confirme que están cerrados. Si trae hallazgos que afectan
solo a la publicación en la LAN, se lo digo y decidimos entre esperar o instalar en
loopback.

Observaciones o condiciones:

```


```

## Estado de mi condición, al 2026-12-12 02:30

**Satisfecha.** Hicieron falta tres rondas más de las previstas, porque la ronda 6 encontró un
defecto que no estaba en la lista: el instalador privilegiado administraba el árbol TLS dentro
de un directorio escribible por la cuenta del servicio (ERR-033, decisión D-25). Se corrigió
en la ronda 7 moviéndolo a `/etc/miautrix-itflow-mcp/tls`. La ronda 8 quitó el protocolo de
acuse entre instalador y servicio, que era una adición mía y había producido defectos en tres
rondas seguidas, la última de ellas un `start` repetido que detenía un servicio sano
(ERR-034).

Dos verificaciones independientes del camino de primera publicación, en distros distintas:

| Quién | Veredicto |
|---|---|
| Revisor Codex `gpt-6.2-sol`, ronda 8 | **Aprueba** la primera publicación TLS, con la ruta de SQLite fijada antes de `install` |
| Arquitecto, mediciones propias en `miau-opus-verify` | Sin defectos en ocho mediciones |

Lo medido en ambos casos: `install` → `configure-public-tls` → `start` devuelve 0 en los tres
pasos con el servicio detenido hasta el final; `{"status":"ok"}` contra la raíz de origen; un
cliente sin esa raíz rechaza el certificado con error 60, de modo que la confianza del sistema
no se amplía; `start` repetido cinco veces deja el servicio activo las cinco; una rotación TLS
interrumpida ya no impide arrancar; y una unidad desparejada o una base por detrás del esquema
sí impiden arrancar, con una sola negativa y sin agotar los reintentos de systemd.

Hallazgos que quedan abiertos, todos **fuera** del camino de la primera instalación:
ERR-035 (alta, rotación), ERR-036 (media, conversión desde un layout que este servidor no
tiene), ERR-037 (media, mover la ruta de la base después de instalar) y ERR-038 (baja,
claridad del mensaje de `start`). Los cuatro están encargados en la ronda 9, que entrará al
servidor como `upgrade` después de instalar. La recuperación de ERR-035 quedó documentada en
la sección 13 del runbook: repetir `configure-public-tls` con los dos PEM reconstruye la
generación completa, sin pérdida de datos.

**Qué falta para ejecutar:** solo su visto bueno presencial. No instalo mientras usted duerme,
aunque la autorización escrita exista: es una acción sobre su servidor que conviene hacer con
usted despierto, y requiere su clave privada, que no he leído ni voy a leer.

## Instalación ejecutada — 2026-12-12

Ejecutada por el arquitecto con la orden presencial del owner («has push a github primero y de ahí procede a instalarlo»), sobre el LXC 10.11.1.30, siguiendo la opción B del runbook.

| Paso | Resultado |
|---|---|
| Requisitos | Debian 13.8, Python 3.13.5 (coincide con los wheels `cp313` del bundle). Se instalaron `python3-venv` y `sqlite3`; `curl`, `openssl` e `iproute2` ya estaban |
| Bundle | 10.4 MB, 39/39 hashes `OK` en origen y otra vez en destino |
| `preflight` | pasa, incluida la prueba de namespaces de systemd en el LXC no privilegiado, que nunca se había podido hacer |
| `install` | `release-49f52ec39457f758`, sin arrancar |
| API key de ITFlow | 32 bytes, `0600` del usuario de servicio, transferida por stdin |
| Identidades | `claude-reader` y `codex-reader`, ambas `reader` mientras el modo es solo lectura |
| `check` y `start` | válido y activo; aislamiento `verified in service namespace` |
| `configure-public-tls` | TLS en `10.11.1.30:8765`, certificado válido hasta 2041-12-07, fuentes `172.16.101.31,10.11.1.91` |
| Pruebas de red | `/healthz` 200 desde origen permitido con la raíz Origin por proceso; 401 sin token; 403 con token válido desde origen no permitido; oyente solo en la IP configurada |
| `itflow_health` | `itflow_available: true`, los seis endpoints de lectura disponibles, `read_only: true`, ruta `loopback` |
| Herramientas | 26 expuestas |
| Reinicio | la unidad vuelve activa y responde 200 |
| Limpieza | la copia de la clave privada en `/root` se borró con `shred`; el par instalado solo vive en `/etc/miautrix-itflow-mcp/tls/current` |

La clave privada del certificado nunca se leyó ni se imprimió: se transfirió por tubería directa sobre SSH y la correspondencia con el certificado se comprobó comparando hashes de clave pública en el servidor.

Defectos encontrados en esta instalación: **ERR-042** y **ERR-043**, los dos en `set-network --bind`, los dos corregidos con pruebas de regresión. Ninguno afectó la instalación, que usa `configure-public-tls`.

### Pendiente de usted

1. **Rote la API key de ITFlow.** Su valor quedó escrito en el transcript de esta sesión al leerla del vault. Funciona y está bien guardada en el servidor, pero conviene emitir otra y revocar esta.
2. **Los tokens de cliente están en `/root/mcp-tokens.txt` del LXC**, modo `0600`. Entréguelos por su gestor seguro, conéctelos en Claude Code y Codex, y borre el archivo.
3. **No se creó snapshot de Proxmox** antes de instalar: eso solo lo puede hacer usted desde la consola. La vuelta atrás disponible es `uninstall` del propio instalador.
4. Quedan el backup de ITFlow antes de cualquier escritura, el rollback en este LXC, A01–A18 y su aceptación.

### Actualización a 1.0.0 — 2026-12-12

Ejecutada sobre la misma instalación, con el camino documentado de `upgrade`.

| Paso | Resultado |
|---|---|
| Respaldo previo | `database-1797078644.sqlite3`, esquema 3, con su SHA-256 |
| `--dry-run upgrade` | `Sin cambios: se ejecutaría upgrade.` |
| `upgrade` | `release-8111079bc0424d93; servicio=activo` |
| `status` | activo, sano, aislamiento verificado, `rollback-target-backup=available` |
| Versión que reporta el servidor | `1.0.0` en `serverInfo` y en `itflow_health` |
| Herramientas y salud tras el upgrade | 26, `itflow_available: true`, `read_only: true` |

Con esto el camino de `upgrade` queda probado en el LXC del owner, no solo en laboratorio. El
`rollback` sigue probado solo en laboratorio (20 ciclos); el respaldo de destino está disponible
por si hace falta.

### Clientes conectados — 2026-12-12

Publicado por el túnel de Cloudflare (D-27), ambos clientes conectan con la confianza por defecto
de Windows, sin ninguna variable de certificado.

| Cliente | Evidencia |
|---|---|
| Claude Code | `claude mcp list` reporta `itflow: https://mcp-flow.miautrix.tech/mcp (HTTP) - ✔ Connected` |
| Codex | expone las **26** herramientas en sesión; `itflow_health` confirma ITFlow accesible y modo solo lectura |
| Servidor | `serverInfo.version = 1.0.0`; `initialize` 200 por SSE a través de Cloudflare |

El catálogo incluye las herramientas de mutación y el modo solo lectura las bloquea: es el
comportamiento previsto, no una omisión.

**Esto da evidencia real para A01** (conexión y descubrimiento: `tools/list` y lectura funcionan,
sin secretos en las respuestas) **y para la mitad de lectura de A16** (clientes MCP: Claude Code y
Codex). La mitad de escritura de A16 y el resto de A02–A15, A17 y A18 siguen pendientes y requieren
el respaldo de ITFlow y el proyecto piloto. Las casillas las marca el owner en
`docs/UAT-CHECKLIST.md`; aquí solo queda anotada la medición.

### Tokens vigentes

| Identidad | Rol | Dónde vive el token del cliente |
|---|---|---|
| `claude-reader` | reader | `.claude.json` del perfil de Claude Code. Rotado dos veces el 2026-12-12 por fugas al transcript (ERR-048); los anteriores devuelven 401 |
| `codex-reader` | reader | `~/.codex/config.toml`, en `http_headers` (ERR-047). Legible también por `CodexSandboxUsers` |

Los valores vigentes están solo en `/root/mcp-tokens.txt` del LXC, modo `0600`, y en la
configuración de cada cliente. Ninguno de los dos vigentes pasó por el transcript.

## Ampliación de alcance de lectura al cliente 1 — 2026-12-12

**Aprobada por el owner** el 2026-12-12, con estas palabras: «si esta bien q sea solo lectura para
las primeras pruebas entonces es aprobado el cambio al alcance instalalo». Es la primera ampliación
de alcance sobre la instalación de producción.

### Por qué

Codex informó que el listado de clientes volvía vacío. La verificación en el LXC descartó un fallo
de la llamada: la clave de API almacenada tiene el mismo hash que la del vault y `clients/read.php`
responde **200** con `count: 1`, el cliente `client_id=1` («Miautrix.tech»). Lo que vaciaba la lista
era el alcance, que solo admitía el cliente interno 0 en los dos filtros de `Policy.allows`. Queda
registrado como ERR-049, junto con el defecto de diagnóstico que lo volvía indistinguible de «ITFlow
no tiene clientes».

### Qué se cambió

| Archivo | Antes | Después |
|---|---|---|
| `/etc/miautrix-itflow-mcp/server.env` | `MCP_ALLOWED_CLIENT_IDS=0` | `MCP_ALLOWED_CLIENT_IDS=0,1` |
| `/var/lib/miautrix-itflow-mcp/identities.toml` | `client_ids = [0]` en las dos identidades | `client_ids = [0, 1]` en las dos |

Los dos archivos se respaldaron antes del cambio en `/root/server.env.bak-20261212-110332` y
`/root/identities.toml.bak-20261212-110332`, modo `0600`. Nada más se tocó: `MCP_READ_ONLY` sigue en
`true` y `MCP_ALLOWED_PROJECT_IDS` sigue vacío.

### Qué se midió después

| Comprobación | Resultado |
|---|---|
| `systemctl is-active` tras el reinicio | `active`, arranque 2026-12-12 11:03:40 EST |
| `status` del instalador | `health=healthy`, `isolation=verified in service namespace`, `release-8111079bc0424d93` |
| `list_clients` por TLS con el token real de `claude-reader` | `ok: true`, un elemento: `client_id: 1`, «Miautrix.tech», `warnings: []` |
| `MCP_READ_ONLY` | `true` — ninguna escritura queda habilitada por este cambio |

El efecto es exactamente que las dos identidades `reader` pueden **ver** el cliente 1 y lo que
cuelgue de él. ITFlow todavía no tiene proyectos, tickets ni documentos: los tres endpoints
responden «No resource (for this client and company) with the specified parameter(s)».

## Upgrade a 1.0.1 y rotación del token de Codex — 2026-12-12

**Aprobado por el owner** el 2026-12-12: «haz el upgrade al servidor con esos dos fixes y rota el
key pero deja una copia en el txt asi lo actualizo en codex luego», y el número de versión en un
mensaje posterior: «v1.0.1».

### Artefactos

Construidos desde el commit de release con `deploy/assemble-release.sh`. Los checksums del bundle se
verificaron **dos veces**: en el equipo de desarrollo y otra vez en el servidor tras desempacar.

| Artefacto | SHA256 |
|---|---|
| `miautrix_itflow_mcp-1.0.1-py3-none-any.whl` | `92ed561788a09ccd32d32735c87117bc4fa024c29419aa9195946f1c8cf1e14e` |
| `release-1.0.1.tar.gz` (el bundle completo, tal como se transfirió) | `534c66c58bb2c178bfab9c1c4159947a54304e3b861164c3a206922dc83b8e3e` |

El hash del tar fue **idéntico** en origen y en destino, así que la transferencia no alteró nada.

### Antes de tocar nada

| Paso | Resultado |
|---|---|
| Respaldo por el instalador | `database-1797093148.sqlite3`, esquema 3 |
| `status` previo | `active`, `health=healthy`, `release-8111079bc0424d93` |
| Copia de `identities.toml` antes de rotar | `/root/identities.toml.bak-rot-*`, modo `0600` |
| Copia de `mcp-tokens.txt` antes de reescribirlo | `/root/mcp-tokens.txt.bak-*`, modo `0600` |

**La snapshot de Proxmox que pide el runbook no se tomó**: no tengo acceso a esa consola. La red de
seguridad usada fue el respaldo del instalador más el `rollback` con destino disponible, que para
1.0.1 es seguro porque no hay cambio de esquema. Queda anotado como desviación del procedimiento.

### Upgrade

| Comprobación | Resultado |
|---|---|
| `upgrade --bundle` | código 0, `release-069568e86ed9af86`, servicio activo |
| `status` posterior | `health=healthy`, `isolation=verified in service namespace`, `interrupted=no`, `rollback-target-backup=available` |
| `itflow_health` por el túnel, desde Claude Code | `mcp_version: 1.0.1`, `reads_authorized: true`, `effective_client_ids: [0, 1]`, los seis endpoints `available` |
| `list_clients` por el túnel | el cliente 1, «Miautrix.tech» |
| Sesión de Claude Code | **siguió conectada**, sin reconectar ni reconfigurar nada |

Los dos arreglos de 1.0.1 están comprobados en producción: `reads_authorized` y
`effective_client_ids` son campos que 1.0.0 no emitía.

### Rotación del token de `codex-reader`

Se rotó el token **Bearer del MCP** de la identidad `codex-reader`, que es el que se actualiza en
Codex. Generado con `new-token` en el servidor; su valor no pasó por el transcript en ningún momento,
solo su `sha256`.

| Comprobación | Resultado |
|---|---|
| `sha256` nuevo en `identities.toml` | presente una vez; el anterior, cero veces |
| Token nuevo contra `initialize` | **200** |
| Token anterior contra `initialize` | **401** — revocado de verdad |
| Un token inexistente | **401** |
| Token de `claude-reader` | **200**, intacto: no se tocó |

El token nuevo queda en `/root/mcp-tokens.txt`, modo `0600`, root. El archivo se reescribió porque
tenía una etiqueta engañosa (`codex-executor`, cuando no existe ninguna identidad `executor`) y una
línea de hash huérfana. Ahora lista solo los **dos tokens vigentes**, con el rol, los clientes, dónde
vive cada uno y las instrucciones exactas para pegarlo en Codex. El anterior se eliminó del archivo
después de comprobar que el servidor lo rechaza.

**Codex dará 401 hasta que el owner pegue el token nuevo** en `~/.codex/config.toml`, bajo
`[mcp_servers.miautrix_itflow.http_headers]`. Eso es lo que él pidió dejar pendiente.

### Lo que sigue sin hacerse

La **API key de ITFlow no se rotó**, y esa sigue pendiente. ITFlow no expone ningún endpoint para
crear claves de API: se emiten desde su interfaz web, por una persona. El procedimiento es: crear una
clave nueva en ITFlow, escribirla en el archivo que apunta `ITFLOW_API_KEY_FILE` sin eco en pantalla,
reiniciar el servicio, comprobar con `itflow_health` que `reads_authorized` sigue en `true`, y
**entonces** revocar la anterior en ITFlow. Importa porque el valor actual llegó al transcript.

## Identidad `orchestrator` y upgrade a 1.0.2 — 2026-12-12

### La identidad

Creada a petición del owner: «ayudame a crear un token de orchestrator». Se eligió `orchestrator` y
no `executor` porque un `executor` **no puede actualizar un proyecto**; solo añade notas, horas,
bloqueos, peticiones de aprobación y completa tareas. Los roles son acumulativos
(`reader 0 < executor 1 < orchestrator 2 < owner 3`), así que `orchestrator` incluye las cinco de
`executor` más proyectos, tareas, plantillas, paquetes de trabajo y documentos.

| Campo | Valor |
|---|---|
| `name` | `claude-orchestrator` |
| `role` | `orchestrator` |
| `client_ids` | `[1]` |
| `project_ids` | `[]` |

`project_ids = []` no es un descuido: una lista vacía **restringe** a nada explícito, y
`Policy.allows` deja pasar además los proyectos que el propio MCP creó, para los roles
`orchestrator` y `owner`. El efecto es que esta identidad puede crear proyectos del cliente 1 y
administrar **solo los que ella misma cree**, sin alcanzar ninguno que el owner cree a mano. Cuando
el owner dé el `project_id` del proyecto piloto, se añade a esa lista: una línea, una recarga,
**sin token nuevo**.

Validada con `check` antes de reiniciar: «Configuration is valid; ITFlow was not contacted». El
token quedó en `/root/mcp-tokens.txt` (`0600`) y su valor no pasó por el transcript.

### Lo que esa prueba descubrió: ERR-051

Al comprobar que el modo solo lectura bloquea una escritura con el token nuevo, la escritura **se
bloqueó** pero el rechazo **no apareció en la auditoría**. El journal mostró
`AttributeError: 'C15Runner' object has no attribute 'audit_refusal'`.

En 1.0.0 y 1.0.1, **ningún intento denegado quedaba registrado**, en producción, desde la primera
instalación. Está en ERR-051 con las tres capas del arreglo. La más importante: las 1079 pruebas
construían un `OperationRunner` desnudo, un cableado que producción nunca usa.

### Upgrade a 1.0.2

| Artefacto | SHA256 |
|---|---|
| `miautrix_itflow_mcp-1.0.2-py3-none-any.whl` | `b6675a346654100e596a8a332c9dc7bd50075c1f71227beb8ef1c9eef6524d3a` |
| `release-1.0.2.tar.gz` | `65b7fac7c55964504048f6e60f8e8d1d0089208ccf6689530b1c1734d9ea1395` |

Hash idéntico en origen y destino. Respaldo previo `database-1797111966.sqlite3`, esquema 3.

| Comprobación | Resultado |
|---|---|
| `upgrade` | código 0, `release-b05132f9f56b22fd`, servicio activo |
| `status` | `health=healthy`, aislamiento verificado, `interrupted=no`, rollback disponible |
| `itflow_health` por el túnel | `mcp_version: 1.0.2`, `reads_authorized: true`, `effective_client_ids: [0, 1]` |
| Escritura con modo solo lectura | `ok: false`, `error.code = "forbidden"`, `retryable: false` — antes era un error opaco |
| Fila de auditoría del rechazo | `claude-orchestrator \| create_project \| denied \| forbidden` — **antes no existía ninguna** |
| `projects_created` y `operations` | 0 y 0: nada se escribió ni se reservó |
| Sesión de Claude Code | siguió conectada durante el upgrade |

Suite al publicar: **1081 pruebas pasan**, 17 omitidas; ruff, formato y `mypy --strict` limpios.

### Lo que falta para escribir de verdad

Sigue siendo del owner, y nada de esto lo hace el agente por su cuenta:

1. El **`project_id`** del proyecto piloto, para acotar la identidad.
2. El **respaldo de ITFlow** confirmado.
3. Decir explícitamente que se habilite la escritura: `MCP_READ_ONLY=false`.

Hasta entonces el modo sigue en `true` y, como se midió arriba, una escritura se rechaza y se audita.

## 2026-12-12 — Escritura habilitada (`MCP_READ_ONLY=false`)

El owner la autorizó explícitamente: *"habilita escritura, el respaldo de ITFlow ya esta hecho,
elimine el snapshot anterior xq todo esta bien, cree uno antes de los cambios y de nuestra
operacion de pruebas de escritura"*. Es la primera vez que el servidor puede escribir en ITFlow.

Condiciones que el owner declaró cumplidas antes del cambio:

| Condición | Estado declarado |
|---|---|
| Respaldo de ITFlow | hecho |
| Snapshot de Proxmox | creado antes del cambio (el anterior se eliminó) |
| Autorización explícita | sí, en el mensaje citado |

De la lista "lo que falta para escribir de verdad", el punto 1 (el `project_id` del proyecto
piloto) **sigue pendiente**: la escritura se habilitó sin acotar la identidad a un proyecto,
porque `claude-orchestrator` tiene `project_ids = []` y alcanza solo los proyectos que el propio
MCP cree (`projects_created`). El alcance por cliente sigue siendo `[1]`.

| Paso | Resultado |
|---|---|
| Respaldo de `server.env` | `/root/server.env.bak-rw-<ts>` |
| `MCP_READ_ONLY` | `true` → `false` |
| `miautrix-itflow-mcp check` | `Configuration is valid; ITFlow was not contacted` |
| Reinicio del servicio | `service=active`, `health=healthy` |
| Aislamiento | `verified in service namespace`, `interrupted=no` |
| `itflow_health` por el túnel | `read_only: false`, `mcp_version: 1.0.2`, `reads_authorized: true`, `effective_client_ids: [0, 1]`, seis endpoints `available` |

Lo que **no** cambió: los techos de cliente (`MCP_ALLOWED_CLIENT_IDS=0,1`), los roles, ni los
gates humanos. `request_approval` sigue siendo obligatorio donde la política lo exige, y la
instrucción del owner de no aprobar gates humanos por cuenta del agente sigue vigente.

## 2026-12-12 — Primera escritura productiva, y la identidad `claude-pm`

La primera escritura la hizo el owner desde su cliente, con `claude-orchestrator`:

| Dato | Valor |
|---|---|
| Operación | `create_project`, `operation_id = miau-itflowMCP-create-20261212` |
| Resultado | `ok: true`, `verification: verified` |
| Proyecto | `project_id = 1`, `PRJ-1`, `miau-itflowMCP`, cliente 1 |
| Referencia MCP | `MCP-REF:49e7361b91d4734f` en la descripción |
| Fila de auditoría | 18, `claude-orchestrator | create_project | succeeded` |

### La segunda escritura falló, y eso confirmó ERR-051 en producción

Al intentar abrir el primer paquete de trabajo desde la sesión del arquitecto, el servidor
respondió `forbidden` y **lo auditó** (fila 21, `claude-reader | create_work_package | denied |
forbidden`). Es la primera vez que un rechazo queda registrado con escritura habilitada: la
causa era simplemente que esa sesión usaba un token de rol `reader`.

### Identidad nueva

| Paso | Resultado |
|---|---|
| Respaldos | `/root/identities.toml.bak-pm-1797117422`, `/root/mcp-tokens.txt.bak-pm-1797117422` |
| Identidad | `claude-pm`, `role = "orchestrator"`, `client_ids = [1]`, `project_ids = []` |
| `token_sha256` | `5440f26f79a54ad9d65bde31593302996a982093d9b9a44c3df516418699d5a8` |
| Token en claro | solo en `/root/mcp-tokens.txt` (0600) del LXC; nunca en el repo ni en el transcript |
| `check` con el entorno del servicio | `Configuration is valid; ITFlow was not contacted` |
| Reinicio | `active`, arranque limpio en el journal |
| Identidades totales | 4 |

El cliente del arquitecto (`mcpServers.itflow` en su perfil) ya apunta al token nuevo, con
respaldo del fichero anterior. **No toma efecto hasta reiniciar esa sesión**: la conexión MCP se
establece al arrancar, y se midió que sigue presentando el token anterior
(`effective_client_ids: [0, 1]`, propio de `claude-reader`, en vez de `[1]`).

## 2026-12-12 — Rotacion del token de `claude-mail`

El agente del proyecto 2 reporto que podia leer pero no escribir: `create_work_package` en el
proyecto 2 devolvia `forbidden`, e `itflow_health` le respondia `effective_client_ids: [0, 1]` en
vez de `[1]`. Su diagnostico —«el token configurado es otro»— era correcto.

**Lo dijo la auditoria, no una conjetura.** Las tres filas que lo prueban:

| Hora (UTC) | Identidad | Herramienta | Resultado |
|---|---|---|---|
| 02:42:19 | `claude-reader` | `list_project_tickets` (proyecto 2) | succeeded |
| 02:42:19 | `claude-reader` | `itflow_health` | succeeded |
| 02:42:33 | `claude-reader` | `create_work_package` | **denied / forbidden** |

Esa sesion autenticaba como `claude-reader`, que es rol lector y no tiene restriccion de cliente,
asi que los dos sintomas encajan exactamente: las lecturas pasan, las escrituras se rechazan y el
alcance de clientes sale `[0, 1]`. Es ademas la **tercera** vez que esta confusion aparece: a mi me
paso al principio de la sesion con el mismo `claude-reader`.

Se comprobo antes de tocar nada que con el token correcto va a funcionar: `claude-mail` esta bien
definida (orchestrator, `client_ids = [1]`, `project_ids = [2]`), el proyecto 2
(`miau-mail-server`) es del cliente 1 y esta abierto, `MCP_READ_ONLY=false`, y la IP de esa maquina
ya esta en `MCP_ALLOWED_SOURCES` —cosa que las lecturas correctas ya demostraban—.

**El token anterior no era recuperable**: el servidor guarda solo `token_sha256`. Asi que se emitio
uno nuevo en vez de buscarlo.

| Paso | Resultado |
|---|---|
| Respaldo previo | `/root/identities.toml.bak-20261212-<hora>`, modo 0600 |
| Hash sustituido | `7cc28ef7...` por `6f3e73de...`, una sola ocurrencia, comprobada antes de escribir |
| Permisos del fichero | `600 miautrix-itflow-mcp:miautrix-itflow-mcp`, sin cambio |
| Identidades en el fichero | 5, sin cambio |
| `check` con **los dos** ficheros de entorno | «Configuration is valid» |
| Reinicio | servicio activo, `health=healthy`, aislamiento verificado, `interrupted=no` |
| Sesion del arquitecto tras el reinicio | `itflow_health` responde `effective_client_ids: [1]`, seis endpoints disponibles |

El valor en claro se escribio en `vault/claude-mail-token.txt`, que esta en `.gitignore`, **sin
salto de linea final** a proposito: un salto copiado cambia el hash y la autenticacion falla. El
valor no paso por el chat ni por el contexto del modelo; el generador imprimio solo su hash.

Comprobacion que le toca a la otra sesion: pegar el token, reiniciarla y llamar `itflow_health`.
Tiene que responder `effective_client_ids: [1]`. Si responde `[0, 1]`, sigue usando el token
anterior.

## 2026-12-12 — Upgrade a 1.1.0 y a 1.1.1

Autorizacion del owner: respondio **«Si, instalala ahora»** a la pregunta de si instalaba 1.1.0 en
10.11.1.30. La 1.1.1 salio de un defecto que se vio **despues** de instalar 1.1.0 (ERR-055: la
descripcion de `phase_id` decia que el servidor no puede listar las fases) y se instalo en la misma
sesion, por ser solo texto y sin cambio de comportamiento.

| Artefacto | SHA256 |
|---|---|
| `miautrix_itflow_mcp-1.1.0-py3-none-any.whl` | `a7ba6786cae90259af4c862f276952649698032ecad041ef9c9343fdda2728a3` |
| `miautrix_itflow_mcp-1.1.1-py3-none-any.whl` | `92fdb06dc362cf2fcafb53a29fb16335320b75db72a5daf8632e7fde82267e00` |

Los dos hashes se compararon en origen y en destino, y coincidieron antes de ejecutar el
instalador. Los bundles traian los 39 ficheros del `SHA256SUMS`. Respaldo previo de 1.1.0:
`database-1797128539.sqlite3`.

| Comprobacion | 1.1.0 | 1.1.1 |
|---|---|---|
| `upgrade` | codigo **0**, `release-88e692de7ebc9795`, servicio activo | codigo **0**, `release-db3dffa9ae697473`, servicio activo |
| `status` | `health=healthy`, aislamiento verificado, `interrupted=no`, rollback disponible | igual |
| Version en el interprete del servicio | `1.1.0` | `1.1.1` |
| `itflow_health` desde la sesion del arquitecto | — | `mcp_version: 1.1.1`, `reads_authorized: true`, seis endpoints `available` |

### Prueba funcional de 1.1 en produccion

`get_project(1)` devolvio las **tres fases** que el owner habia creado a mano, con sus nombres,
su numero y sus cuentas de tickets: «Definicion y Version 1.0» cerrada el 2026-12-12 con 141194
segundos, «Soporte 1.X y Pruebas» con tres tickets abiertos y «Desarrollo 1.5 GUI y Mejoras» con
uno. Despues, `update_work_package(ticket_id=10, phase_id=2)` devolvio
`verification: verified` y `ticket_project_phase_id: 2`. Es la primera vez que el MCP coloca un
ticket en una fase, y lo hizo sobre su propio paquete de trabajo.

El codigo de salida se leyo de un fichero, no de una tuberia, por lo aprendido en 1.0.3.

### Desviacion de procedimiento

Sin snapshot de Proxmox previo, como en 1.0.1, 1.0.2 y 1.0.3, con la autorizacion expresa del
owner del 2026-12-12. Se anota igual: ninguna version ha roto nada, y eso no es una garantia sobre
la siguiente. No hubo migracion de base de datos en ninguno de los dos upgrades y el `rollback`
del instalador siguio disponible.

## 2026-12-12 — Upgrade a 1.0.3

| Artefacto | SHA256 |
|---|---|
| `miautrix_itflow_mcp-1.0.3-py3-none-any.whl` | `190e50f473d0f70e00820fa1b5476ef84a4f051146d84e992d0c6281ce610c7f` |
| `release-1.0.3.tar.gz` | `941601c7f586434f4bbae179b15b917c39586904295303ecb6e7db9fef51d82f` |

Hash idéntico en origen y destino, y los **39 ficheros** del `SHA256SUMS` verificados en el
servidor. Respaldo previo `database-1797125927.sqlite3`.

| Comprobación | Resultado |
|---|---|
| `upgrade` | código **0**, `release-3ad64d334df88e2a`, servicio activo |
| `status` | `health=healthy`, aislamiento verificado, `interrupted=no`, rollback disponible |
| Versión en el intérprete del servicio | `1.0.3` |
| `itflow_health` por el túnel | `mcp_version: 1.0.3`, `reads_authorized: true`, seis endpoints `available` |
| **Prueba funcional de ERR-054** | `complete_task` del task 7 devolvió `verification: verified` y `warnings: []`. Antes devolvía `pending` con dos avisos |

### Dos tropiezos del arquitecto, para que no se repitan

**El `--bundle` apunta al directorio `deploy/`, no a la raíz del release.** La primera llamada usó
`/root/stage-1.0.3/release-1.0.3` y el instalador respondió «SHA256SUMS falta o está vacío», que es
cierto en esa ruta y engañoso como diagnóstico: el fichero existía y tenía 39 líneas, una carpeta
más abajo. `verify_bundle` lee `bundle / "SHA256SUMS"`. El runbook debería mostrar la ruta completa
con `deploy` al final.

**El código de salida leído tras una tubería es el del último comando de la tubería.** El primer
intento imprimió `codigo=0` después de un `| tail`, cuando el instalador había fallado. La segunda
vez se redirigió a un fichero y se leyó `$?` del propio instalador. Un `0` leído así no prueba nada.

### Desviación de procedimiento, de nuevo

Sin snapshot de Proxmox previo, como en 1.0.1 y 1.0.2. El owner lo autorizó expresamente: *"no te
preocupes x los snapshoots el MCP no ha quebrado nada vamos bien"*. Queda registrado porque el
runbook lo pide y porque la razón de la autorización —que hasta hoy nada se ha roto— no es una
garantía sobre la próxima vez. No hubo migración de base de datos y el `rollback` del instalador
siguió disponible en todo momento.

## 2026-12-13 — Upgrade a 1.1.3 (cierra ERR-058 en producción)

El owner autorizó la instalación en el mismo mensaje en que aprobó el orden de trabajo: *"si
procedemos con tu orden sugerido"*, donde el primer paso era instalar 1.1.2 y 1.1.3 juntas. El
servidor venía de **1.1.1**, así que este upgrade entrega las dos versiones intermedias de una vez:
1.1.2 (un solo parser de identificadores de ITFlow, ERR-056) y 1.1.3 (una lista explícita de
proyectos vuelve a restringir, ERR-058).

| Artefacto | SHA256 |
|---|---|
| `miautrix_itflow_mcp-1.1.3-py3-none-any.whl` | `0e119d06e3c95a31d710cda45311faa1f4319f6b5ff79537970e36b0b74cc607` |

Hash idéntico en origen y destino. Los **39 ficheros** del `SHA256SUMS` verificados en el servidor:
`sha256sum -c` devolvió código **0** y 39 líneas `OK`, leído de un fichero y no de una tubería.

| Comprobación | Resultado |
|---|---|
| `upgrade` | código **0**, `release-024a4bb7607dce66`, servicio activo |
| Versión en el intérprete del servicio | `1.1.3` |
| Arranque | `Application startup complete`, uvicorn escuchando en `https://10.11.1.30:8765` |
| Aislamiento | el `ExecStartPre` del unit es `check-isolation.py`: que el servicio esté `active` **es** la comprobación pasada |
| `itflow_health` | `mcp_version: 1.1.3`, `read_only: false`, seis endpoints `available` |
| Rollback | `release-db3dffa9ae697473` (1.1.1) sigue en `releases/`, 8 releases disponibles |

### La prueba que importa, medida y no supuesta

ERR-058 se verificó con el propio token de `claude-mail` (`project_ids = [2]`), **solo con lecturas**:

| Llamada | Antes de 1.1.3 | Después |
|---|---|---|
| `list_project_tickets(project_id=1)` | devolvía los **siete** tickets del proyecto 1 | `not_found` |
| `list_project_tickets(project_id=2)` | funcionaba | funciona, 9 tickets (MST-8…MST-16) |

`not_found` y no `forbidden` es la forma correcta: un fallo de alcance no debe confirmar que el
proyecto existe. La segunda fila es la que prueba que el arreglo no se pasó de frenada.

### Nota sobre el aislamiento, para no engañar al lector

`check-isolation.py` ejecutado a mano como `root` **falla** con *"ITFlow config.php is readable in
the service namespace"*, y eso es lo esperado: fuera del sandbox de systemd, `root` sí lo lee. La
comprobación solo significa algo dentro del namespace del unit, donde systemd la ejecuta antes de
cada arranque. Si alguien la corre a mano y lee el fallo como un hallazgo, está midiendo su propia
shell.

### Desviación de procedimiento

Sin snapshot de Proxmox previo, como en todos los upgrades anteriores, por la autorización
permanente del owner. Sin migración de base de datos. Rollback disponible en todo momento.

---

## 2026-12-13 — Upgrade a 1.5.0 (panel, configuracion en SQLite, sin rollback)

**Aprobacion del owner:** «ya hice la snapshot, procede con la instalación», despues de que se le
dijera por escrito que esta version no tiene vuelta atras.

**Snapshot de Proxmox: SI, tomada por el owner antes del upgrade.** Es el primer upgrade con
snapshot y no es casualidad: es el primero sin rollback.

| Paso | Medicion |
|---|---|
| Huella del wheel | `2c2303766556a71896d7d79d5baad8eb29755b2c9831331271512bf137f58ff4`, identica en local y en el servidor |
| Sumas de verificacion en el servidor | **39 de 39 OK**, salida 0 |
| `upgrade` | salida **0** → `release-19ed712786ee1933` |
| `status` | `service=active`, `health=healthy`, `isolation=verified in service namespace`, `interrupted=no` |
| Version por `itflow_health` | **1.5.0** |

### La migracion, verificada por medicion y no por el mensaje del instalador

| Comprobacion | Resultado |
|---|---|
| Esquema | `user_version 5`, con `identities`, `admin_users`, `mcp_settings`, `mcp_secrets` y `admin_audit` |
| Identidades migradas | **5**: `claude-reader`, `codex-reader`, `claude-orchestrator`, `claude-pm`, `claude-mail`, cada una con huella de 64 caracteres |
| Secretos | una sola fila, `itflow_api_key` sin identidad asociada: la key del proceso, como manda la migracion |
| Ajustes migrados | `allowed_client_ids`, `allowed_project_ids`, `allowed_sources`, `itflow_base_url`, `itflow_host_header`, `read_only`, mas las marcas de importacion |
| Originales | `identities.toml.migrated` e `itflow-api-key.migrated`, intactos y sin destruir |
| `MCP_SECRET_KEY` | **generada por el instalador** y presente en `server.env`. Nunca se imprimio ni entro en la base |
| Las dos trampas de la seccion 9b | `ITFLOW_BASE_URL` e `ITFLOW_HOST_HEADER` quedaron comentadas con `# MCP 1.5: active value is in SQLite; retained seed:` |
| Fuente activa segun `itflow_health` | `itflow_api_key_source=mcp_secrets`, `itflow_base_url_source=mcp_settings`, `itflow_host_header_source=mcp_settings` |

### G22, cerrado en el servidor y no antes

La API key del fichero `.migrated` **no aparece** en el fichero de base de 540.672 bytes, en ninguna
de sus cuatro formas: bytes crudos, ASCII, hexadecimal y base64. Y el servicio descifra bien, porque
`reads_authorized` es verdadero y los seis endpoints de lectura responden `available`. Cifrada en
reposo y utilizable en caliente, que es exactamente lo que D-39 pedia. La clave nunca se imprimio:
solo se comparo, y de la key solo se registro el prefijo de su `sha256`.

### G01 y G21, medidos en produccion

| Caso | Medicion |
|---|---|
| G01, panel apagado | `MCP_GUI_ENABLED` ausente, es decir `false`. `/` → **404**, `/login` → **404**, `/healthz` → **200** |
| G21, rechazo de rollback | `rollback --preview` → salida **1**, `No se permite rollback a una version anterior a 1.5.0` |

### Un defecto encontrado al medir, no al leer

`status` sigue imprimiendo `rollback-target-backup=available` mientras `rollback` se rechaza. Las dos
frases son ciertas por separado y juntas prometen una vuelta atras que no existe. Registrado como
**ERR-060** y se arregla sobre 1.5, por D-63.

### Lo que quedo apagado, a proposito

El panel. Encenderlo es un segundo paso con su propia aprobacion, y antes hace falta crear el primer
administrador con `admin-create` por SSH, porque el panel no crea administradores (D-60).

Las herramientas de credenciales de 1.2 llegaron a produccion dentro de esta version, pero estan
**inertes**: `credentials_configured` es falso porque no se ha configurado la contrasena de
descifrado. Encenderlas es una decision del owner que sigue abierta.

### Desviacion de procedimiento

Ninguna. Es el primer upgrade de este proyecto sin desviaciones: snapshot tomada, sumas verificadas
en destino, y comprobacion posterior con `status` y con mediciones propias.

---

## 2026-12-13 — Encendido del panel en produccion

**Aprobacion del owner:** «enciende el panel».

Cambio: una sola linea, `MCP_GUI_ENABLED=true` en `server.env`. `check` valido la configuracion con
salida 0, reinicio con salida 0, y `status` despues: servicio activo, `health=healthy`, aislamiento
verificado, sin interrupciones.

| Ruta | Antes (panel apagado) | Ahora |
|---|---|---|
| `/` | 404 | **303** (redirige a `/login`) |
| `/login` | 404 | **200** |
| `/logout` | 404 | **303** |
| `/api/users` | 404 | **401** |
| `/api/session` | 404 | **401** |
| `/static/panel.css` | 404 | **200** |
| `/healthz` | 200 | **200**, sin cambio |

**La puerta del MCP no se movio:** `itflow_health` sigue respondiendo con version 1.5.0, lecturas
autorizadas y los seis endpoints `available`, despues de encender el panel.

### La invariante de las dos puertas, medida en produccion

| Prueba | Resultado |
|---|---|
| Cabecera `Authorization: Bearer` contra `/api/users` | **401** — un token del MCP no abre el panel |
| Cookie de sesion fabricada contra `/api/users` | **401** — la firma no se puede falsificar |
| `POST /login` sin token CSRF | **403**, rechazado antes de mirar credencial alguna |

### Cero administradores, y eso es lo correcto

`admin_users` tiene **0 filas**. Nadie puede entrar al panel todavia, ni el owner ni un atacante que
llegue a `/login`. **No hay contrasena por defecto y no la puede poner el agente**: el primer
administrador lo crea el owner por SSH con `admin-create`, que pide la contrasena por terminal y no
la acepta por argumento ni la imprime. El agente no la conoce en ningun momento, que es la razon de
que esa provision viva en el instalador y no en el panel (D-60).

### Higiene

La copia temporal de `server.env` que se tomo antes del cambio se borro en cuanto el cambio quedo
verificado, porque contenia `MCP_SECRET_KEY` y el diseno prohibe dejar copias de material de clave.

### Desviacion de procedimiento

Sin snapshot previa a este cambio. Es una linea de configuracion reversible editando el mismo
fichero y reiniciando, no una migracion, asi que la snapshot del upgrade sigue sirviendo.

## 2026-12-13 — Upgrade a 1.6.1

Autorizado por el owner con la snapshot ya tomada: «ya hice la snapshot, instala 1.6.1». La
versión **1.6.0 nunca se instaló**, por decisión propia: lleva ERR-064.

| Paso | Resultado |
|---|---|
| Bundle | `dist/release-1.6.1`, 11 MB. **39/39 hashes `OK` en origen y otra vez en destino**, salida 0 las dos veces |
| Estado previo | `release-19ed712786ee1933` (1.5.0), `service=active`, `health=healthy`, `interrupted=no` |
| `upgrade` | `Upgrade completado: release-fafe483431e36831; servicio=activo`, salida **0** |
| `status` después, como manda el runbook | `service=active`, `health=healthy`, `isolation=verified in service namespace`, `interrupted=no`, salida 0 |
| Versión instalada | `1.6.1`, leída del paquete del propio venv del servicio |
| Esquema de base | `user_version = 5`, **sin cambio**, como estaba previsto |
| Datos | 1 administrador y 5 identidades, intactos |

### Lo que se midió, y no solo se supuso

| Comprobación | Medición |
|---|---|
| `/healthz` por el oyente real | `{"status":"ok"}` |
| Rutas del panel | `/` → **303**, `/login` → **200**, `/healthz` → **200**, `/mcp` → **401** sin token |
| `itflow_health` desde mi propia conexión de agente, por el túnel | `mcp_version: 1.6.1`, `itflow_available: true`, los seis endpoints de lectura `available`, `read_only: false`, `credentials_configured: false` |
| **ERR-064**, el arreglo del panel | `panel.js` en el venv instalado tiene `loginError` dos veces y **cero** ocurrencias del `showStatus` defectuoso |
| **ERR-062**, el mensaje nuevo | Ejecutado `admin-create` con el servicio activo: responde «The service is holding the database… Stop it, create the administrator, and start it again» con los tres comandos, salida 2. **Nada quedó a medias**: `admin_users` sigue en 1 y no hay fila `admin.created` nueva |

### Un hallazgo que cambia una limitación

**Por primera vez desde 1.5 el rollback existe de verdad.** `status` imprime
`rollback-target-backup=available`, y esta vez **no miente**: `rollback --preview` responde
`Rollback preparado: release-19ed712786ee1933; restaurar base=no`, con salida 0.

La razón es que el destino es **1.5.0**, que comparte el esquema 5 con 1.6.1, así que la guarda de
D-36 —que rechaza volver por debajo de 1.5— no se dispara. ERR-060 describía exactamente la
situación contraria: `status` anunciando un respaldo utilizable mientras el instalador rechazaba
el rollback. Esa frase ya no es engañosa porque el rollback que anuncia es real.

**Lo que esto no cambia:** volver **por debajo de 1.5** sigue prohibido, y la snapshot de Proxmox
sigue siendo la red de seguridad para ese caso.

### Lo que queda abierto después de instalar

- **S-24**: la raíz Origin de Cloudflare sigue en el almacén de confianza del sistema del LXC.
  **No la toqué**: el owner no se ha pronunciado, y quitarla es un cambio en su servidor. Nada del
  MCP la necesita.
- **G5 y G6** siguen sin cerrarse, y la mitad de producción de A03–A18 sigue sin levantarse.
- El ensayo de recuperación y la segunda barrera del panel están **movidos a 2.0** por D-65.

**Desviación de procedimiento: ninguna.** Snapshot antes, bundle verificado dos veces, `status`
después del `upgrade` y no en lugar de él, y cada afirmación de arriba medida en el servidor.

### Validación posterior pedida por el owner: «actualiza un ticket y compara los tools»

**Comparación de herramientas.** Las 26 documentadas para 1.6.0 contra las 26 que 1.6.1 expone
hoy: `diff` vacío. Ninguna añadida, quitada ni renombrada. Las tres de credenciales siguen sin
registrarse porque `credentials_configured: false`, que es lo previsto.

**Escritura real, que de paso cierra dos casos de aceptación en producción.**

| | |
|---|---|
| Operación | `update_work_package` sobre MST-3 (ticket 7), campo `details`, con `expected_updated_at` |
| Resultado | `ok: true`, **`verification: verified`** |
| Antes → después | `ticket_updated_at` 2026-12-12 20:03:46 → 2026-12-13 19:25:31 |
| Auditoría | fila 203, `claude-pm · update_work_package · succeeded`, 38 ms, cliente 1 / proyecto 1 / ticket 7 |
| Estado del ticket | **sin tocar**, sigue en `New`. Por D-62 el cierre es del owner |

Repetí la misma operación con el **mismo** `operation_id`: devolvió el resultado guardado sin
volver a escribir. Las pruebas de que no hubo segundo POST son tres y no una: `ticket_updated_at`
no se movió —ITFlow lo habría subido—, `operations` tiene una fila y `operation_steps` tiene un
solo paso `update_ticket · succeeded`. La auditoría sí tiene dos filas y **debe** tenerlas, porque
audita cada llamada y no cada POST.

Con esto **A04 y A10 pasan a tener evidencia de producción**, y el recuento sube de 2 a 4 de 18.

---

## 2026-12-14 — Upgrade a 1.7.0 (identidad y permisos por agente)

**Esta entrada se escribe el mismo día pero después del hecho, y hay que decirlo.** La
instalación de 1.7.0 ocurrió a las 00:54 y su medición quedó en `docs/ESTADO-ACTUAL.md` y en
la conversación, no aquí, que es donde debía estar. Lo que consta y se puede comprobar hoy en
el servidor:

| | |
|---|---|
| Release | `release-cf5ab6f05b8c54d0`, creada el 2026-12-14T00:54 |
| Respaldo previo | `database-1797227669.sqlite3`, de la misma hora |
| Snapshot de Proxmox | **no se tomó**; el owner decidió instalar igualmente (D-68) |
| Migraciones | 006, 007 y 008, las tres de datos |
| Verificación | el owner pidió comprobarla con una escritura real, y se hizo |

**Desviación de procedimiento: dos.** No hubo snapshot, por decisión explícita del owner, y la
medición no se escribió en este documento el mismo día. La segunda la corrige esta entrada.

---

## 2026-12-14 — Upgrade a 1.8.0 (gestión de proyectos y WBS)

**Autorización:** el owner escribió «instala 1.8». Es la aprobación que faltaba desde que 1.8.0
quedó empaquetada; sin ella no había criterio de salida de 1.8.

| | |
|---|---|
| Release | `release-bd5ef4a862360f48`, creada el 2026-12-14T06:58 |
| Versión anterior | 1.7.0, `release-cf5ab6f05b8c54d0`; sigue en disco |
| Respaldo previo | `database-1797249480.sqlite3`, tomado por el propio `upgrade` |
| Snapshot de Proxmox | **no se tomó**, por la misma decisión del owner (D-68) |
| Migraciones | **ninguna**: 1.8.0 no toca el esquema, que sigue en `user_version` 9 |
| `upgrade` | código 0 |
| `status` **después**, no en lugar del código | `service=active`, `health=healthy`, `isolation=verified in service namespace`, `interrupted=no` |
| Versión en el intérprete del servicio | `1.8.0` |
| `itflow_health` por MCP | `mcp_version: 1.8.0`, `itflow_available: true`, los seis endpoints de lectura disponibles |

### Procedencia del artefacto, comprobada y no supuesta

El wheel del bundle `dist/release-1.8.0` corresponde **byte a byte** al commit `704312c`, la
punta de la rama `release/1.8.0`, que hoy queda etiquetada `v1.8.0`. Se comprobó comparando el
hash de cada módulo `.py` del wheel contra el mismo fichero en ese commit: cero diferencias.

Esto importa porque `main` nunca llevó la versión 1.8.0 en `pyproject.toml` —el salto vive solo
en la rama de release—, así que sin esa comparación «lo instalado es lo que hay en el
repositorio» habría sido una suposición. Ahora es una medición, y la etiqueta la deja
localizable.

### El criterio de salida de 1.8, medido en producción

Era lo único que le faltaba a 1.8, y necesitaba precisamente esta instalación.

| | |
|---|---|
| Herramienta | `get_project_wbs` sobre el proyecto representativo (`miau-itflowMCP`, id 1) |
| Fases | 4, más el grupo de tickets sin fase |
| Tickets | 15 |
| Tareas | 5, todas bajo dos tickets de la fase 1 |
| `complete` | **`true`** |
| `inconsistencies` | ninguna |
| `warnings` | ninguna |
| Con y sin tareas | las dos llamadas, con el mismo árbol |

No se archivó ni desarchivó ningún proyecto: `archive_project` y `unarchive_project` quedan
instaladas y sin ejercitar en producción, porque archivar un proyecto real del owner no es algo
que el agente decida.

### Lo que queda abierto después de instalar

- **1.9, pasos 2 y 3**: siguen esperando las cinco preguntas de `docs/PLAN-1.9.md`.
- **1.11** está en `main` y **no instalada**; su hueco propio —agentes concurrentes reales contra
  producción— sigue necesitando una ventana del owner.
- **1.7, paso 7**: el segundo administrador del panel sigue sin designar.
- **S-24**: la raíz Origin de Cloudflare sigue en el almacén de confianza del LXC, sin tocar.

**Desviación de procedimiento: una.** No hubo snapshot de Proxmox, por la decisión D-68 que el
owner ya había tomado para 1.7.0 y que no revocó. El respaldo de la base sí se tomó, y desde 1.5
no hay rollback por comando: la red de seguridad real habría sido la snapshot. Queda escrito que
no la hubo.
