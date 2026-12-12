# Notas de versión — Miautrix ITFlow MCP

## 1.0.2 — 2026-12-12

Licencia: AGPL-3.0-or-later · Corrección **recomendada para cualquier instalación**.

Las 26 herramientas, los endpoints y los contratos siguen iguales. No hay migración de base de
datos y los clientes conectados no necesitan tocar nada.

### Por qué actualizar

En 1.0.0 y 1.0.1, **ningún intento denegado se registraba en la auditoría**. El rechazo funcionaba
—una escritura en modo solo lectura se bloqueaba de verdad— pero no dejaba rastro, y el cliente
recibía un error opaco sin código.

La causa: `C15Runner`, el envoltorio de compatibilidad que está activo en **todos** los despliegues,
no implementaba `audit_refusal`. El envoltorio de herramientas lo llama en sus cuatro caminos de
rechazo, así que cada uno terminaba en `AttributeError`.

Se encontró midiendo en el servidor real, no en una prueba: al comprobar que el modo solo lectura
bloquea una escritura, el bloqueo ocurrió pero la fila de auditoría no apareció.

### Qué cambia

| Capa | Arreglo |
|---|---|
| El defecto | `C15Runner.audit_refusal` delega en el runner envuelto |
| El tipo | `audit_refusal` entra en el protocolo `Runner` y se quitan los cuatro `cast(Any, ...)` que cegaban a mypy |
| La causa de fondo | el fixture de pruebas envuelve con `C15Runner` igual que producción, así que la batería deja de probar un cableado que no se publica |

Esa tercera es la que importa a futuro: las 1079 pruebas construían un `OperationRunner` desnudo.
Al corregirlo salió a la luz que una prueba esperaba 2 peticiones donde producción hace 4, por las
dos sondas de compatibilidad que la batería nunca había visto.

### Qué comprobar después del upgrade

| Comprobación | Esperado |
|---|---|
| `serverInfo.version` | `1.0.2` |
| Una escritura con modo solo lectura activo | error con código `forbidden`, **y** una fila nueva en `audit` con `outcome` de rechazo |
| Herramientas expuestas | 26, las mismas |

---

## 1.0.1 — 2026-12-12

Licencia: AGPL-3.0-or-later · Versión de corrección sobre 1.0.0, instalada el mismo día.

Las **26 herramientas, los endpoints y los contratos son los mismos**. No hay cambio de
comportamiento en ninguna lectura ni escritura, ni migración de base de datos, ni nada que tocar en
los clientes: quien ya esté conectado sigue conectado después del `upgrade`.

### Por qué existe

Al leer datos reales por primera vez, el listado de clientes volvió vacío y nada en la respuesta
decía por qué. La causa era de configuración —el alcance solo admitía el cliente interno 0— pero
destapó dos huecos de **diagnóstico** en el producto, los dos corregidos aquí.

### Qué cambia

- **ERR-049.** Un listado vacío ya se puede diagnosticar, y el listado sigue sin insinuar nada.
  `itflow_health` informa a cada llamante de **su propio** alcance efectivo: `effective_client_ids`,
  la intersección del alcance de su identidad con la allowlist global, y
  `scope_narrowed_to_projects_or_tickets`. El listado permanece **idéntico byte a byte** haya o no
  filas fuera de alcance, porque lo contrario le diría a un ejecutor acotado que existe algo que no
  puede ver. Un primer intento de advertir dentro del propio listado violaba esa garantía y lo
  rechazaron las pruebas compartidas de lectura; queda escrito en S-17 de
  [SECURITY.md](SECURITY.md) para que no vuelva a intentarse.
- **ERR-050.** `itflow_health` separa alcanzable de autorizada. Publica `reads_authorized` aparte de
  `itflow_available`, y advierte cuando **todos** los endpoints comprobados responden `denied`,
  señalando la API key y su caducidad. Antes, una clave inválida o caducada se leía como un ITFlow
  sano, porque un rechazo de ITFlow prueba que ITFlow contesta.

### Qué comprobar después del upgrade

| Comprobación | Esperado |
|---|---|
| `status` del instalador | `health=healthy`, release nueva, `isolation=verified in service namespace` |
| `serverInfo.version` por MCP | `1.0.1` |
| `itflow_health` | `reads_authorized: true` y `effective_client_ids` con su alcance real |
| Herramientas expuestas | 26, las mismas |

El `rollback` a 1.0.0 es seguro: no hay cambio de esquema que deshacer.

---

## 1.0.0 — 2026-12-12

Licencia: AGPL-3.0-or-later · Primera versión instalada y en marcha.

### Qué es

Un servidor MCP que da a Claude Code y Codex acceso acotado y auditado a ITFlow. Lee y, cuando se
habilita explícitamente, escribe a través de la API HTTP de ITFlow, dejando una fila de auditoría
por invocación. Nunca toca la base de datos de ITFlow.

Si no sabe qué es un MCP, o es su primera instalación, empiece por
[GUIA-PASO-A-PASO.md](GUIA-PASO-A-PASO.md).

### Sobre el número de versión

La definición original llamaba «v0.1» a este alcance y reservaba «v1.0» para la estabilización
posterior a v0.2 y v0.3. El owner decidió publicar este alcance como **1.0** porque está completo,
probado e instalado. Lo que la definición ponía en v0.2 (dependencias DAG, operaciones reanudables,
importación de planes con preview/diff) y v0.3 (reportes de portafolio, Windmill y Hermes) **no
está construido** y pasa a 1.1 y 1.2.

### Qué trae

- Las **26 herramientas** del contrato de la sección 5 de la definición, una por una.
- Identidades por cliente con roles `reader`, `executor`, `orchestrator` y `owner`, allowlists de
  cliente y proyecto, y modo `MCP_READ_ONLY`.
- Idempotencia por `operation_id`, relectura de verificación después de cada escritura, y auditoría
  local en SQLite.
- Transportes stdio y Streamable HTTP, el segundo con token Bearer estático por cliente, filtro de
  direcciones de origen, y TLS con el par rotado de forma atómica por generaciones.
- Instalador idempotente con `preflight`, `install`, `upgrade`, `rollback`, `backup`,
  `configure-public-tls` y `uninstall`, más unidad de systemd con aislamiento verificado desde
  dentro del propio proceso.

### Qué no hace, a propósito

- **No aprueba gates humanos.** Ninguna herramienta los aprueba y ningún rol los habilita.
- **No borra, no archiva, no toca finanzas, credenciales ni usuarios**, y no manda correo público.
- **No reintenta una escritura.** Si no se puede confirmar, queda `outcome_unknown` y lo concilia
  una persona, en vez de arriesgar un duplicado.
- **Hermes no es un cliente soportado** (D-24): su cliente MCP valida contra el almacén de
  certificados de Windows y no documenta una variable de confianza por proceso.
- **No se expone a internet**, ni directamente ni a través del proxy de Cloudflare.

### Estado verificado

| | |
|---|---|
| Pruebas | 1075 pasadas, 17 omitidas por ser propias de POSIX |
| Calidad | ruff, formato y `mypy --strict` limpios |
| Defectos | 48 registrados; 47 cerrados y 1 aceptado en [ERROR_LOG.md](ERROR_LOG.md); ninguno llegó a producción |
| Instalación | LXC Debian 13.8 con Python 3.13.5, TLS en LAN, solo lectura |
| Aislamiento | `verified in service namespace`, comprobado dentro del proceso del servicio |
| Red | oyente solo en la IP configurada; 401 sin token; 403 desde origen no permitido con token válido |
| ITFlow | `itflow_health` con los seis endpoints de lectura disponibles |

### Artefactos

| Archivo | SHA-256 |
|---|---|
| `miautrix_itflow_mcp-1.0.0-py3-none-any.whl` | `829e99603c0c9f01eef330c20255b101211eb262cf7408f70b8e9b7408c0bd08` |
| `miautrix_itflow_mcp-1.0.0.tar.gz` | `0da3b4cf0c627d4a77bc89db9b543ae2039c0da9b32808a9e097df8bcb0924b0` |
| `miautrix-itflow-mcp-1.0.0-source.zip` | `1bba4b68a941030981b6ed6f240cbe2c3e690d7674fe03bb48bd42c16493204a` |

Los tres están en `dist/release/`, fuera de git, con su `SHA256SUMS`. Verifique
con `sha256sum -c SHA256SUMS` antes de instalar. El bundle de despliegue se arma aparte con
`deploy/assemble-release.sh`, que incluye su propio `SHA256SUMS` de 39 archivos y un archivo
`TARGET` con la versión de Python y la arquitectura previstas.

### Avisos de instalación

- **Fije `MCP_DB_PATH` antes de `install`.** Moverlo después deja la base sin preparar (ERR-037).
- **Use `configure-public-tls`, no `set-network`,** para pasar a LAN con TLS.
- **Ejecute `status` después de cada `upgrade`.**
- **Haga snapshot en Proxmox** antes de instalar, actualizar o volver atrás.

### Pendiente

- Las pruebas de aceptación A01–A18 las ejecuta el owner, con [UAT-CHECKLIST.md](UAT-CHECKLIST.md).
- El respaldo de ITFlow confirmado antes de habilitar cualquier escritura.
- Los smoke tests con Claude Code y Codex usando sus tokens.
- El rollback probado en el LXC del owner; en laboratorio son 20 ciclos verificados.

---

## 0.1.0.dev0 — 2026-12-12

Primer paquete completo, nunca instalado; sustituido el mismo día por 1.0.0. El alcance funcional
es el mismo: la diferencia es que 1.0.0 se instaló, se midió en el servidor real y corrigió los dos
defectos que esa instalación encontró (ERR-042 y ERR-043).

### Cómo se construyó

Cada grupo de trabajo pasó por un autor y por al menos una revisión independiente que repetía las
mediciones en vez de creerlas, en una distro desechable. El instalador necesitó doce rondas.

Vale la pena saber qué clase de defectos aparecieron, porque explica por qué se invirtió tanto: un
instalador privilegiado que administraba el árbol TLS dentro de un directorio escribible por la
cuenta del servicio (ERR-033); un `start` repetido que detenía un servicio sano (ERR-034); una
reversión que podaba la generación TLS que acababa de restaurar, con el daño invisible hasta el
siguiente reinicio (ERR-039); y un arnés de pruebas que aceptaba una aserción fallida, es decir, un
instrumento de medición roto (ronda 12).
