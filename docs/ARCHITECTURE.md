# Arquitectura y contratos de código

Baseline de la tarea 0.2. Los módulos marcados **congelado** solo los cambia el arquitecto; la columna «Tarea» del punto 3 es autoría histórica y no asigna propiedad. Reglas de la API: [API-CONTRACT.md](API-CONTRACT.md). Seguridad: [SECURITY.md](SECURITY.md).

## 1. Plataforma

- Python 3.12 o posterior. El LXC usa Debian 13.
- `mcp` 2.3.x (`mcp.server.mcpserver.MCPServer`), `httpx`, `pydantic` 2. Pruebas con `pytest` y `anyio`. Calidad con `ruff` y `mypy --strict`.
- `uv` con lockfile. Paquete `miautrix_itflow_mcp` en `src/`.
- Código, nombres y docstrings en inglés. Documentación del proyecto en español.

## 2. Flujo

```text
cliente MCP -> identidad -> permiso de herramienta -> preparar (lee ITFlow)
            -> permiso de alcance real -> reservar operación -> POST -> releer -> auditar
```

Las lecturas siguen el mismo camino sin reserva ni POST. Ninguna herramienta llama a la API para escribir fuera del `OperationRunner`.

## 3. Módulos, y quién escribió cada uno

**La columna «Tarea» es autoría histórica, no una cerradura.** Los números son tareas del plan de
construcción original —0.2, 1.1, 1.2, 1.3, 2.x— y **no** versiones del producto; «Codex A/B/C/D» son
los workers que escribieron cada módulo entonces. Un worker de hoy puede modificar cualquiera de
estas filas sin pedir permiso por esta tabla.

Escrito así porque la tabla frenó a un worker de la ronda 3 de la versión 1.5: leyó que `server.py`
pertenecía a «1.3 Codex C» y `storage/` a «1.2 Codex B», entendió que eran versiones y que los
módulos estaban asignados, y paró a preguntar antes de implementar. Leyó bien; el documento engañaba.

**La única cerradura viva es la palabra «congelado»**, y solo alcanza a la primera fila. En esos
módulos un worker puede *añadir* —un campo opcional con valor por defecto, una variable conocida
nueva, un miembro de enum— y debe nombrar en su reporte cada fichero congelado que tocó. No puede
cambiar la semántica de lo que ya existe: renombrar, cambiar un tipo, cambiar un valor por defecto o
alterar una validación. Para eso, pregunta al arquitecto.

`policy.py` no está congelado y aun así se trata con más cuidado que lo que está: el bloque del
alcance restringido arregla un fallo de seguridad medido en producción (ERR-058) y tiene pruebas que
lo fijan. No se toca sin decirlo.

| Ruta en `src/miautrix_itflow_mcp/` | Contenido | Tarea que lo escribió |
|---|---|---|
| `errors.py`, `models.py`, `entities.py`, `endpoints.py`, `ports.py`, `config.py`, `text.py` | Contratos | 0.2, **congelado** |
| `client.py` | `HttpxITFlowApi` | 1.1 Codex A |
| `observability.py` | Registro estructurado y proyección del paquete de diagnóstico | 1.12 arquitecto |
| `identity.py`, `policy.py`, `runner.py`, `storage/` | Identidad, permisos, pipeline, SQLite | 1.2 Codex B |
| `server.py`, `__main__.py`, `tools/__init__.py`, `tools/health.py` | Servidor MCP y arranque | 1.3 Codex C |
| `tools/projects.py` | Proyectos y clientes | 2.1 Codex A |
| `tools/tickets.py` | Tickets y notas | 2.2 Codex B |
| `tools/tasks.py` | Tareas y gates | 2.3 Codex A |
| `tools/documents.py` | Documentos | 2.4 Codex D |
| `tests/fakes/`, `deploy/`, `docs/UAT.md`, `docs/RUNBOOK.md` | Simulador, despliegue, UAT | 1.4 Codex D |

Cada tarea escribe sus pruebas en `tests/<módulo>/`. `pyproject.toml` y `uv.lock` son de 1.3; el resto pide las dependencias al arquitecto.

## 4. Contratos

### `errors.py`

`ErrorCode` (StrEnum): `invalid_input`, `unauthenticated`, `forbidden`, `not_found`, `conflict`, `precondition_failed`, `operation_mismatch`, `operation_in_progress`, `outcome_unknown`, `upstream_rejected`, `upstream_denied`, `upstream_unavailable`, `rate_limited`, `unsupported`, `internal`.

- `AppError(code, message, retryable=False)`: base. `message` es un texto propio y seguro; nunca contiene respuesta de ITFlow, secretos ni trazas.
- `UpstreamRejected(AppError)`: ITFlow **no** escribió. Se sabe con certeza.
- `UpstreamUncertain(AppError)`: pudo haber escrito. Código `outcome_unknown`, nunca `retryable`.

### `endpoints.py`

`ReadEndpoint` y `WriteEndpoint` (StrEnum) contienen solo las rutas de la matriz de API-CONTRACT.md, más `ticket_replies/read.php`. Es una lista cerrada: no existe `task_approvals/approve.php`, ni cierre, borrado o `ticket_replies/update.php`. Desde 1.8 si existen `projects/archive.php` y `projects/unarchive.php`, que son reversibles; `projects/complete.php` y `projects/reopen.php` siguen fuera por ser cierres del owner (D-67), y el contrato de rutas prohibidas lo comprueba nombrando las dos excepciones una a una.

### `models.py`

- `Role`: `reader`, `executor`, `orchestrator`, `owner`.
- `ToolName` (StrEnum): las 41 herramientas. Tres conjuntos disjuntos que las cubren todas:
  `MUTATIONS` (escriben en ITFlow, llevan `operation_id`), `LOCAL_WRITES` (cambian el estado de
  este servidor y nada en ITFlow: las tres reclamaciones de 1.11; **no** llevan `operation_id`,
  porque no hay POST que conciliar, y `tools/__init__.py` rechaza una que lo declare) y
  `READ_TOOLS = frozenset(ToolName) - MUTATIONS - LOCAL_WRITES`. `MCP_READ_ONLY` bloquea las dos
  primeras. Los roles mínimos viven en `MUTATION_MIN_ROLE` y `LOCAL_WRITE_MIN_ROLE`.
- `UNSCOPED_READS`: el conjunto cerrado de lecturas que no tienen alcance de cliente que
  comprobar —hoy `itflow_health` y `list_categories`—. El runner lo consulta en vez de llevar
  una herramienta escrita a mano en un `if`.
- `Identity(name, role, client_ids, project_ids, ticket_ids)`: inmutable. `client_ids` es un conjunto explícito, donde 0 es interno. `project_ids` y `ticket_ids` son un conjunto o `None` (sin restricción adicional).
- `Scope(client_id: int, project_id: int | None, ticket_id: int | None)`: alcance **leído de ITFlow**, nunca tomado del agente.
- `Verification`: `verified`, `pending`, `not_applicable`.
- `ErrorInfo(code, message, retryable)`.
- `ToolResult(ok, operation_id, entity_type, entity_id, data, verification, error, warnings)`: respuesta de todas las herramientas. `ok` y `error` son excluyentes. `warnings` (`tuple[str, ...]`, vacío por defecto, último campo) se admite en resultados correctos y fallidos: son avisos fijos nuestros, nunca textos de ITFlow, valores de argumentos ni secretos. El runner conserva como máximo 10, de 200 caracteres como máximo, sin repetidos y en orden. Solo recorta la longitud; que un aviso no lleve contenido es responsabilidad de la herramienta que lo crea.
- `OperationId`: string de 8 a 128 caracteres, `^[A-Za-z0-9][A-Za-z0-9._:-]*$`.

### `entities.py`

Modelos de **salida** con `extra="ignore"`: `Client`, `Project`, `ProjectStats`, `Ticket`, `Task`, `Approval`, `Reply`, `Document`. Declaran solo los campos permitidos; nada más sale del MCP. Normalizan IDs a `int`, fechas vacías a `None` y HTML a texto. Ninguno incluye `ticket_url_key`, `ticket_url`, notas de cliente ni datos fiscales.

Cada entidad tiene `from_api(row)` y, salvo `Client`, `scope()`. `Task` y `Approval` toman su alcance del ticket.

### `ports.py`

```python
class ITFlowApi(Protocol):
    async def read(self, endpoint: ReadEndpoint, params: Mapping[str, int | str] = ...) -> list[dict[str, Any]]: ...
    async def read_all(self, endpoint: ReadEndpoint, params: Mapping[str, int | str] = ..., *, max_items: int = 1000) -> list[dict[str, Any]]: ...
    async def write(self, endpoint: WriteEndpoint, body: Mapping[str, Any]) -> WriteResult: ...

class IdentityProvider(Protocol):
    def current(self) -> Identity: ...            # AppError(unauthenticated) si no hay

class Policy(Protocol):
    def authorize_tool(self, identity: Identity, tool: ToolName) -> None: ...
    def authorize_scope(self, identity: Identity, tool: ToolName, scope: Scope) -> None: ...
    def allows(self, identity: Identity, scope: Scope) -> bool: ...   # para filtrar listados

class Runner(Protocol):
    async def read(self, tool: ToolName, call: Callable[[Identity], Awaitable[ReadOutcome]]) -> ToolResult: ...
    async def mutate(self, tool: ToolName, operation_id: str, payload: Mapping[str, Any],
                     prepare: Callable[[Identity, str], Awaitable[Plan]]) -> ToolResult: ...
```

- `read` devuelve `[]` si ITFlow responde "sin resultados". Con `read_all`, superar `max_items` es un error, no un recorte silencioso.
- `WriteResult(insert_id, count, extra)`. `extra` se usa internamente y nunca se devuelve al agente.
- `ReadOutcome` declara siempre su alcance, de una de estas tres formas. Así ninguna herramienta puede olvidar el filtro:
  - `ReadOutcome.single(entity_type, entity_id, data, scope)`: el runner autoriza `scope`.
  - `ReadOutcome.listing(entity_type, items, parent=None)`: cada `ScopedItem(scope, data)` se filtra **en el runner** con `policy.allows`. Si hay `parent`, se autoriza antes.
    - Un listado **no revela nada** de lo que el filtro descartó, ni por una cuenta ni por una advertencia: añadir una fila fuera de alcance deja la respuesta idéntica byte a byte. Es la garantía que comprueba `read_listing_hides_rows`, y la razón es que lo contrario le diría a un ejecutor acotado que existe un cliente o un proyecto que no puede ver. La contrapartida es que un listado vacío no se explica solo; el llamante lo diagnostica con `itflow_health`, que le informa de **su propio** alcance efectivo (`effective_client_ids`, `scope_narrowed_to_projects_or_tickets`) y de nada más (ERR-049).
  - `ReadOutcome.unscoped(entity_type, data)`: el runner solo lo acepta de `itflow_health`.
- `Plan(entity_type, scope, steps, already_satisfied=None, precheck=None)`. `precheck() -> None` contiene las condiciones que dejan de cumplirse por efecto de la propia escritura, como "no existe una tarea con ese nombre". El runner lo ejecuta solo si ningún paso se ha intentado todavía; así una operación dudosa se puede conciliar. `prepare` no debe lanzar esas condiciones. Si el cambio ya está aplicado, `already_satisfied` lleva la entidad y no se hace ningún POST.
- `Step(name, endpoint, body, verify, reconcile)`:
  - `verify(WriteResult) -> VerifiedEntity`: relee y comprueba. Si todo lo enviado está como se pidió devuelve `verified=True`. Si algún campo difiere (un responsable desconocido que ITFlow guarda como 0, un texto recortado) devuelve los datos REALES actuales con `verified=False` y un aviso fijo por campo, por ejemplo `assigned_to: ITFlow stored a different value.`, sin el contenido del valor. Solo lanza si no puede leer o encontrar la entidad.
  - `reconcile() -> VerifiedEntity | None`: busca, solo leyendo, si la escritura ya ocurrió. Una entidad con `verified=False` es una escritura confirmada con verificación pendiente.
  - `VerifiedEntity(entity_id, data, verified=True, warnings=())`. `verify`, `reconcile` y `already_satisfied` pueden llevar avisos informativos con `verified=True`. En `already_satisfied` no se escribe nada y `verified` se ignora. `data` admite claves de envoltorio que crea nuestro código (`notes`, `blockers`, `ready`); todo campo que venga de ITFlow sale de `entities.py`.
  - `ReadOutcome` admite `warnings` opcionales con avisos fijos, que el runner copia al resultado.
- El segundo argumento de `prepare` es `ref`, la referencia que hay que escribir en ITFlow.
- `AppContext(settings, api, policy, runner, identities, database=None)`: lo que recibe cada módulo de herramientas. `database` solo lo usan las herramientas que guardan estado local (las reclamaciones de 1.11); si falta, responden `unsupported` en vez de fingir que guardaron algo.

Cada módulo de `tools/` expone `def register(mcp: MCPServer, app: AppContext) -> None`.

### `text.py`

- `to_itflow_html(text)`: escapa HTML y convierte saltos de línea.
- `from_itflow_html(html)`: texto plano, sin ejecutar ni cargar nada.
- `operation_ref(identity, operation_id, secret)`: `MCP-REF:` y 16 caracteres hexadecimales de HMAC-SHA-256. La clave aleatoria de 32 bytes se guarda en `meta` de SQLite. `strip_operation_refs(text)` elimina referencias aportadas por quien llama antes de enviar cualquier texto a ITFlow.

## 5. Operaciones de escritura

Clave única: `(identidad, operation_id)`. El hash se calcula sobre la herramienta y el payload en JSON canónico.

| Situación | Resultado |
|---|---|
| Nueva | Reserva `pending` en una transacción, y después POST |
| Mismo hash, `succeeded` | Devuelve el resultado guardado, sin POST |
| Mismo hash, `pending` | `operation_in_progress` |
| Mismo hash, `failed` reintentable | Continúa desde el paso que falló |
| Mismo hash, `failed` definitivo | Devuelve el mismo error |
| Mismo hash, `unknown` | Si algún paso llegó a `attempting`, `written`, `unknown` o `succeeded`, reconcilia sin repetirlo; si no se encuentra, devuelve `outcome_unknown` y revisión humana. Si no hay ningún paso intentado, ejecuta el flujo normal |
| Hash distinto | `operation_mismatch` |

- Orden exacto: identidad, rol y modo de solo lectura, validación de argumentos, **buscar la operación**, `prepare`, permiso de alcance, `precheck`, reservar, POST. Cada rechazo se audita una vez sin argumentos. Una operación `succeeded` se devuelve sin llamar a `prepare`, autorizando el alcance guardado con ella.
- Pasar de `failed` o `unknown` a `pending` es atómico: de dos reintentos simultáneos, solo uno continúa.
- **Un paso `unknown` nunca se vuelve a enviar.** Si `reconcile` no lo encuentra o falla, la operación sigue `unknown`.
- Todo replay con un paso intentado tiene un plazo total de 20 segundos desde la primera lectura de almacenamiento, incluidos `prepare`, alcance, `precheck`, reserva y conciliación. Si vence, devuelve `outcome_unknown`, no reintentable, y pide conservar el mismo `operation_id`. Un rechazo de alcance no incluye el ID guardado.
- Cada paso pasa por `attempting` antes del POST y `written` justo después, antes de releer. Un fallo inesperado en `attempting` es `unknown`.
- El registro de un proyecto creado se guarda en la misma transacción que `written`.
- Desde la reserva, la operación termina aunque el cliente se desconecte.
- Al arrancar, una reserva `pending` con algún paso intentado pasa a `unknown`; una reserva sin fila de paso intentado pasa a `failed` reintentable e indica conservar el mismo `operation_id`. Los estados `attempting` pasan a `unknown`. Si no se puede leer el historial, se devuelve `internal` reintentable; `outcome_unknown` requiere evidencia de un intento.
- Cada llamada usa una clave de auditoría estable; incluso si vencen el plazo externo y la tarea propia en distinto orden, la invocación deja como máximo una fila. Si una negativa no se puede auditar, la respuesta lo indica; si el resultado de escritura es incierto, se conserva y se añade un aviso de auditoría.
- El permiso de herramienta y alcance se comprueba también al devolver un resultado guardado.
- POST correcto con relectura fallida: `succeeded` con `verification: pending` y el aviso fijo «The write was accepted but could not be re-read; check it in ITFlow.». Nunca se repite el POST.
- `verify` o `reconcile` con `verified=False`: escritura confirmada, `verification: pending`, con sus avisos. Nunca se repite el POST ni se vuelve a concilar un paso ya confirmado.
- Varios pasos: los avisos de todos se conservan en orden y sin repetidos; un paso sin verificar hace `pending` todo el resultado (nunca se «mejora» a `verified`). Si el runner no puede guardar el resultado de una escritura confirmada, añade el aviso fijo «The write was accepted but its outcome could not be fully recorded; check it in ITFlow.».
- Los avisos y la marca de verificación se guardan con cada paso y con la operación (`operation_steps.verified`, `warnings_json`; `operations.warnings_json`). Una repetición devuelve exactamente el mismo resultado, avisos incluidos, también tras reiniciar. Un fallo definitivo repetido devuelve también los avisos de los pasos anteriores.
- Cada paso guarda su estado. `complete_task` usa dos: nota de evidencia y completar.

Los listados de documentos cuentan bytes en el límite del transporte, antes de que HTTPX decodifique o descarte un búfer parcial. También cuentan los fragmentos recibidos antes de un fallo de lectura, por lo que los reintentos no restablecen el presupuesto. El último fragmento ya entregado puede exceder el límite restante hasta en un fragmento de transporte; se detiene la lectura antes de aceptar más bytes o iniciar otro intento.

| Respuesta a un POST | Clasificación |
|---|---|
| No se pudo conectar | Rechazado, reintentable |
| 429 | Rechazado, reintentable, `rate_limited` |
| 400, 405, o 2xx con `success: "False"` explícito | Rechazado, definitivo, `upstream_rejected` |
| 401, 403 | Rechazado, definitivo, `upstream_denied` |
| 404 | Rechazado, definitivo, `unsupported`: el endpoint no existe en ese ITFlow |
| Cualquier otra cosa: timeout o corte tras conectar, 3xx, 5xx, otros 4xx, JSON inválido, 2xx sin un `success` reconocible | **Incierto** |

En lecturas se usan los mismos códigos; los fallos de conexión, 3xx, 5xx y respuestas ilegibles son `upstream_unavailable`. `unauthenticated` y `forbidden` se refieren siempre a quien llama al MCP, nunca a ITFlow. Cada llamada tiene además un plazo total, no solo por fase.

El cliente limita a cuatro las peticiones simultáneas a ITFlow en todo el proceso, también entre hilos y bucles; esperar un turno consume el plazo total. Cada identidad admite ocho llamadas simultáneas y 120 en una ventana móvil de 60 segundos; se libera una llamada al cumplir exactamente 60 segundos. Excederlo produce `rate_limited` sin petición upstream. Una lectura de documentos deja de consumir la respuesta al alcanzar los 8 MiB acumulados, con el plazo total de listado incluido en cada petición.

`MCP-REF` se añade a la descripción del proyecto y del documento, a los detalles del ticket y a las notas. Las tareas no tienen un campo para ella: se concilian por nombre exacto en el ticket y, si hay más de una coincidencia, pasan a revisión humana.

## 6. Permisos

| Herramientas | reader | executor | orchestrator | owner |
|---|---|---|---|---|
| Lecturas y `prepare_project_closure` | Sí | Sí | Sí | Sí |
| `add_internal_note`, `log_work`, `report_blocker`, `request_approval`, `complete_task` | — | Sí | Sí | Sí |
| `create_*`, `update_*`, `apply_project_template`, `resolve_work_package` | — | — | Sí | Sí |

El rol `owner` no puede aprobar por MCP: nadie puede. Además del rol:

1. El cliente debe estar en la allowlist global y en la de la identidad.
2. Después se aplica la restricción de proyecto, según la entidad:
   - **Solo cliente** (clientes, documentos, crear un proyecto): basta el punto 1, y tampoco se aplica el punto 3.
   - **Proyecto o ticket con proyecto:** si `MCP_ALLOWED_PROJECT_IDS` está definida, el proyecto debe estar en ella o haber sido creado por este MCP.
   - **Ticket sin proyecto:** se rechaza si `MCP_ALLOWED_PROJECT_IDS` está definida, salvo que el ticket esté en `ticket_ids` de la identidad.
3. Por último, la restricción de la identidad. Si no tiene `project_ids` ni `ticket_ids`, no hay más límites. Si tiene alguno, se permite cuando se cumple **una** de estas condiciones:
   - el ticket está en `ticket_ids`;
   - el proyecto está en `project_ids`;
   - la identidad escribe `project_ids = []` —es decir, **no nombra ningún proyecto propio**—, su rol es `orchestrator` u `owner`, y el proyecto fue creado por este MCP.
   La tercera condición cambió con ERR-058. Antes no exigía `project_ids = []`, así que una lista explícita de proyectos dejaba de significar algo en cuanto el MCP creaba un proyecto: una identidad con `project_ids = [2]` alcanzaba también el proyecto 1. `None` y `[]` **no** son lo mismo a propósito: `None` es «no declaro restricción de proyecto» y `[]` es «no reclamo ninguno, dame lo que cree el servidor».
4. Un `executor` debe tener `ticket_ids` o `project_ids`; si faltan, el arranque falla. Con solo `ticket_ids` no ve proyectos completos, **y desde ERR-058 el código cumple esa frase** también cuando el proyecto lo creó el MCP.
5. `MCP_READ_ONLY=true`, valor por defecto, rechaza todas las mutaciones.

Una entidad fuera de alcance responde igual que una inexistente: `not_found`.

## 7. Configuración

| Variable | Significado | Defecto |
|---|---|---|
| `ITFLOW_BASE_URL` | `https://…`; `http://` solo para loopback | obligatoria |
| `ITFLOW_API_KEY_FILE` o `ITFLOW_API_KEY` | Key. Es preferible el archivo; definir ambas es un error | obligatoria |
| `ITFLOW_DECRYPT_PASSWORD_FILE` o `ITFLOW_DECRYPT_PASSWORD` | Descifrado de credenciales; es opcional, definir ambas es un error y sin ella no se registran esas herramientas | — |
| `ITFLOW_CA_FILE` | CA adicional, por ejemplo la de origen de Cloudflare | — |
| `ITFLOW_TIMEOUT_SECONDS` | Timeout por fase | 20 |
| `ITFLOW_APPROVER_USER_ID` | Usuario que aprueba los gates. Sin él, `request_approval` responde `unsupported` | — |
| `ITFLOW_STATUS_MAP` | Estados semánticos a IDs, por ejemplo `blocked=3`. Rechaza 4 y 5 | vacío |
| `MCP_IDENTITIES_FILE` | TOML con identidades | obligatoria |
| `MCP_STDIO_IDENTITY` | Nombre de la identidad usada en stdio | obligatoria en stdio |
| `MCP_ALLOWED_CLIENT_IDS` | Lista, por ejemplo `0,12` | obligatoria |
| `MCP_ALLOWED_PROJECT_IDS` | Lista; vacío significa sin restricción adicional | vacío |
| `MCP_READ_ONLY` | Bloquea mutaciones | `true` |
| `MCP_DB_PATH` | Archivo SQLite | obligatoria |
| `MCP_TRANSPORT` | `stdio` o `http` | `stdio` |
| `MCP_BIND`, `MCP_PORT` | Escucha HTTP. `MCP_BIND` es loopback o una única dirección privada concreta (RFC 1918 en IPv4, ULA `fc00::/7` en IPv6). Nunca `0.0.0.0`, `::`, nombres de host ni direcciones públicas. Fuera de loopback exige TLS y `MCP_ALLOWED_HOSTS` explícito, con cualquier transporte | `127.0.0.1`, `8765` |
| `MCP_TLS_CERT_FILE`, `MCP_TLS_KEY_FILE` | Certificado y clave PEM que sirve uvicorn. Se definen las dos o ninguna; deben existir y ser legibles. En POSIX la clave no admite permisos para grupo ni otros | — |
| `MCP_ALLOWED_SOURCES` | Direcciones IP o redes CIDR desde las que se aceptan conexiones, separadas por comas. Obligatoria y no vacía si `MCP_BIND` no es loopback. Redes estrictas, solo rangos privados o loopback (los mismos que `MCP_BIND`); se rechazan `0.0.0.0/0`, `::/0`, rangos públicos y prefijos más cortos que /16 (IPv4) o /48 (IPv6). El servidor acepta siempre loopback y la propia `MCP_BIND`, y filtra con la dirección real del par antes de autenticar; nunca usa `X-Forwarded-For` | vacío |
| `MCP_LOG_FORMAT` | `text` o `json`. En `json` cada línea es un objeto con una **lista blanca de campos**; un campo fuera de ella no se escribe, se descarte como se descarte. Se lee del entorno **antes** de cargar la configuración, porque el momento en que la configuración falla es cuando hace falta el registro; un valor desconocido cae a `text` en vez de impedir el arranque, y el validador denuncia la errata | `text` |
| `MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS` | Validación de cabeceras. Con `MCP_BIND` fuera de loopback, `MCP_ALLOWED_HOSTS` es obligatorio y la parte del host no admite comodines (`10.0.0.5:*` sí) | loopback, vacío |

```toml
[[identity]]
name = "codex-executor"
role = "executor"
token_sha256 = "<sha256 hexadecimal de un token aleatorio de 32 bytes>"
client_ids = [0]
project_ids = [12]
# ticket_ids = [101, 102]
```

Cualquier valor desconocido, duplicado o inválido impide arrancar. Los tokens se guardan solo como hash.

## 8. Transporte

- **stdio:** la identidad viene de `MCP_STDIO_IDENTITY`. Los logs van a stderr; stdout es solo del protocolo.
- **HTTP:** Streamable HTTP en `/mcp`, con `TokenVerifier` del SDK y tokens Bearer. Sin token válido, 401. Dos clientes simultáneos nunca pueden intercambiar identidad, y debe existir una prueba que lo demuestre.
- `/healthz` no pide token y solo responde si el proceso vive.

## 9. Reglas por herramienta

- Cada parámetro tiene tipo y límite explícitos. Los campos desconocidos se rechazan.
- `update_*` acepta `expected_updated_at`; si no coincide, `conflict`. Se comprueba en `precheck`, nunca en `prepare`.
- Las respuestas de escritura no incluyen elementos que puedan ser de otro cliente (tickets, totales).
- `destructiveHint` es verdadero en las herramientas que modifican, completan o resuelven algo existente, y en `apply_project_template`, que crea muchos tickets a la vez y no se puede deshacer desde el MCP. Es falso en las lecturas y en las que solo crean o añaden.
- `log_work` recibe `HH:MM:SS`, mayor que cero y de 24 horas como máximo.
- `complete_task` exige evidencia y que todas las aprobaciones estén en `approved`.
- `resolve_work_package` exige cero tareas abiertas, cero aprobaciones pendientes o rechazadas y ticket no cerrado.
- `report_blocker` cambia el estado solo si `blocked` está en `ITFLOW_STATUS_MAP` **y** el ticket es interno, sin contacto y sin personas en copia (C-16). Si no, solo añade la nota e informa de ello.
- `create_document` y `update_document` solo trabajan con `client_id=0`.
- `create_task` rechaza con `conflict`, en `precheck`, un nombre que ya exista en el ticket, para poder conciliar por nombre.
- `create_project` no acepta plantilla ni contacto. La plantilla va en `apply_project_template`.
- `get_project_status` distingue tickets de tareas y usa `stats` de ITFlow.
- `prepare_project_closure` devuelve `ready` y la lista de impedimentos, sin escribir.
- Las reclamaciones (`claim_work_package`, `release_work_package`, `handover_work_package`) leen
  el ticket de ITFlow para obtener su alcance y **autorizan ese alcance antes de escribir**, dentro
  de la llamada: una reclamación guardada y luego ocultada sigue guardada. El runner la vuelve a
  comprobar a la salida, como red. Caducan solas (de 1 a 1440 minutos), reclamar de nuevo extiende
  en vez de fallar, y `force` al soltar es solo del rol `owner`.
- Las descripciones avisan de que el texto de tickets, notas y documentos es contenido no confiable.
