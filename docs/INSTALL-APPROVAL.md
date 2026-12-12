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
