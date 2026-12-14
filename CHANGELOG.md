# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/). Versionado [SemVer](https://semver.org/lang/es/).

Cada entrada indica el ID de la tarea. Los agentes proponen la entrada en su reporte; el arquitecto la añade al integrar, para evitar conflictos entre worktrees.

## [No publicado] — en `main`

Lo construido después de 1.8.0 y que todavía **no se ha empaquetado ni instalado**. En producción
corre 1.8.0; esto va detrás de ella.

### Añadido
- **1.9, paso 1 — mesa de servicio en modo lectura**: `list_contacts`, `list_assets`,
  `list_software`, `list_kb_articles` y `list_categories`. A quién se escribe, de qué equipo habla
  el ticket, qué licencia tiene, qué conocimiento se puede citar y qué valores admiten las listas.
  Las columnas con secretos —`software_key`, `contact_pin` y todo `*_notes`— **no salen**, porque
  `entities.py` declara los campos en vez de dejar pasar la fila, y hay pruebas que las siembran a
  propósito para comprobarlo.
- **1.11 — coordinación entre agentes**: `claim_work_package`, `release_work_package`,
  `handover_work_package` y `list_work_claims` (migración 009). Una reclamación caduca sola de 1 a
  1440 minutos, reclamar de nuevo extiende, soltar es solo del dueño salvo `force` del owner, y un
  traspaso deja constancia de quién venía. **Vive solo en este servidor**: quien mire el ticket en
  ITFlow no verá la reclamación. Ver `docs/PLAN-1.11.md`.
- **Panel: «Agent coordination»** (`GET /api/coordination`). Las reclamaciones, con las caducadas
  marcadas, y las operaciones abiertas (`pending` o `unknown`). Solo contabilidad: ni `payload`, ni
  resultado, ni texto alguno de ITFlow (D-41). No toca ITFlow, así que responde con ITFlow caído,
  que es cuando un operador mira.

- **1.12, cuatro de nueve entregables — lo que operar esto en serio necesitaba.** Ninguno añade
  una herramienta MCP, y eso es correcto: son del operador, no del agente. Ver
  `docs/PLAN-1.12.md`.
  - **Registro estructurado** (`MCP_LOG_FORMAT=json`): una línea JSON por llamada, con **lista
    blanca de campos**. Un campo fuera de ella **se descarta**, no se recorta ni se marca; un
    valor que no es escalar tampoco pasa, aunque su clave esté permitida. Los hechos salen del
    **mismo diccionario que escribe la fila de auditoría**, así que registro y auditoría no pueden
    discrepar. La línea se emite **antes** de intentar escribir la fila, de modo que cuando lo que
    falla es la tabla de auditoría el registro es el único rastro que queda. En modo `text` la
    línea por llamada **no** se emite: sin formateador no llevaría campos, y sería ruido y un
    cambio de volumen en `journalctl` que nadie pidió; el fallo de persistencia sí sale en los dos
    modos.
  - **Métricas** (`GET /api/metrics`), derivadas de la auditoría y no de un contador: un contador
    vive en un proceso, se pone a cero al reiniciar y puede discrepar de la fila de la misma
    llamada. Se reporta el **p95**, no la media, porque una media esconde la cola que el operador
    busca.
  - **Exportación de auditoría** en CSV y JSON lines, con las columnas de la rejilla. **No** lleva
    `detail_json`, que es texto libre que escribió un administrador; la rejilla lo enseña en
    pantalla, un archivo viaja más lejos. La descarga **se audita**, con su número de filas.
  - **Paquete de diagnóstico sin secretos**, en el panel (`GET /api/diagnostics`) y en la consola
    (`miautrix-itflow-mcp diagnostics`, que no necesita panel, ni oyente HTTP, ni cuenta de
    administrador). Es una **proyección explícita**: cada campo está nombrado, así que el próximo
    campo que alguien añada a `Settings` no aparece por omisión. La base se abre en solo lectura, y
    si la base es justo lo que está roto el paquete se construye igual con esos campos en `null`.

### Corregido
- **ERR-068**: el configurador de registro nuevo quitaba **todos** los manejadores del logger raíz
  antes de poner el suyo, para no duplicar líneas. La raíz es compartida: en producción habría
  desactivado en silencio cualquier manejador que el operador añadiera, y en las pruebas arrancó el
  de `caplog` y dejó a tres pruebas ajenas sin ver las líneas que afirman. Ahora el manejador propio
  lleva nombre y solo se quita ese. Lo encontró la pasada completa, no el fichero en aislamiento.

### Cambiado
- **`LOCAL_WRITES`, un tercer conjunto en `models.py`.** Hasta ahora una herramienta escribía en
  ITFlow o leía. Una reclamación no es ninguna de las dos: no lleva `operation_id` —no hay POST que
  conciliar— pero `MCP_READ_ONLY` la bloquea igual que a una escritura. `READ_TOOLS` pasa a ser lo
  que queda al quitar los otros dos conjuntos, y una prueba exige que los tres cubran el enum.
- **`UNSCOPED_READS`** sustituye al `if` escrito a mano del runner para `itflow_health`: las
  lecturas sin alcance de cliente son ahora un conjunto cerrado con su criterio escrito.
- 41 herramientas declaradas (38 activas sin la contraseña de descifrado), 19 mutaciones.

## [1.8.0] — 2026-12-14

Versión **menor**: gestión de proyectos. Tres herramientas nuevas —32 en total, 19 de escritura— y
dos vistas nuevas en el panel. **Sin migraciones de datos**: esta versión no toca el esquema.

### Añadido
- **`get_project_wbs`**: el proyecto como árbol de fases, tickets y tareas en **una** llamada.
  Topes de 100 tickets y 200 tareas por ticket, dichos en las advertencias cuando recortan. Los
  tickets sin fase van en un grupo propio en lugar de perderse. Dice `complete: true|false` en vez
  de insinuar que el árbol está entero, y las incoherencias de datos salen en `inconsistencies`
  en lugar de ocultarse. El alcance se comprueba **por ticket**, no solo en la raíz.
- **`archive_project` y `unarchive_project`**, rol mínimo `orchestrator`. Idempotentes **por
  estado**: pedir lo que ya es cierto devuelve un plan satisfecho y no hace POST. Archivar un
  proyecto completado se rechaza con `precondition_failed`, porque la finalización es del owner
  (D-67). Completar, reabrir y borrar **no se exponen**, y el contrato de rutas prohibidas lo
  comprueba nombrando las dos excepciones una a una en vez de dejar de comprobar.
- **Conjunto efectivo de herramientas por identidad** en el panel, calculado por el servidor con la
  misma función que responde la petición real, así que la columna y la política no pueden
  discrepar.
- **`POST /api/capabilities`**: prueba cada endpoint de lectura con la credencial de esa identidad y
  responde una palabra por endpoint. Nunca una fila, un recuento ni texto de ITFlow (D-41). Los
  huecos conocidos de la API se publican como tabla fija, porque sondear una capacidad que ITFlow
  nunca publicó solo inventaría una respuesta.
- **`docs/MANUAL-STEPS.md`**: para cada hueco de la API, qué falta, por qué, qué sí puede el MCP y
  los pasos exactos a mano en ITFlow. Fases, completar y reabrir, borrar, secretos de credenciales
  y los límites del panel.

### Criterio de salida, cumplido
- **Instalada en producción el 2026-12-14** con la aprobación del owner, sin snapshot previa (D-68),
  como `release-bd5ef4a862360f48`: `upgrade` código 0, `status` con `service=active`, `health=healthy`
  y aislamiento verificado en el namespace del servicio. El artefacto instalado es **exactamente**
  la punta de `release/1.8.0` (`704312c`): los módulos del wheel coinciden byte a byte con ese commit.
- **Proyecto representativo de punta a punta** contra el ITFlow real: `get_project_wbs` sobre
  `miau-itflowMCP` devolvió 4 fases más el grupo sin fase, 15 tickets y 5 tareas, con
  `complete: true`, sin incoherencias y sin advertencias, con y sin tareas.

## [1.7.0] — 2026-12-14

Versión **menor**: identidad de agente y permisos. Cada agente pasa a tener un identificador
estable, un token que caduca y, si se quiere, un conjunto de herramientas más estrecho que su rol.
**Tres migraciones de datos** (006, 007, 008); el rollback entre versiones 1.5 y posteriores deja el
servicio en la anterior pero **no devuelve la base** (D-35, D-36).

### Añadido
- **Identificador estable por agente** (`agent_id`, migración 006). El nombre es una etiqueta que un
  humano puede cambiar; esto no. Va también en cada fila de auditoría.
- **Rotar el token** de un agente sin tocar su identidad ni su historial, y **reactivar** una
  identidad revocada. Antes, revocar era de ida y rotar el bearer exigía dar de alta otro nombre y
  perder el historial.
- **Caducidad por identidad** (migración 007): 90 días por defecto, el plazo que elija el operador
  entre 1 y 3650 días, y un «no caducar» detrás de una advertencia de seguridad que se puede
  cancelar (D-66). Rotar reinicia el plazo. **Las identidades que ya existen quedan sin caducidad**,
  porque caducar tokens vivos en una migración deja agentes fuera sin avisar.
- **Permisos por herramienta** (migración 008): listas «solo estas» y «nunca estas» por identidad,
  que **solo pueden estrechar** lo que da el rol. Se parte del conjunto del rol y los pasos
  siguientes solo quitan, así que ampliar es imposible por construcción, no por validación.
- **Última actividad y recuento por agente** en el panel, calculados de la propia auditoría.
- **Prueba de conexión por identidad**: responde una palabra de un vocabulario fijo, el código HTTP
  y los milisegundos. Nunca la clave, ni su longitud, ni texto de ITFlow (D-41).
- **Editar alcances y listas** de una identidad existente sin tocar su token, su caducidad ni su
  `agent_id`. La auditoría guarda el antes y el después.

### Corregido
- **ERR-066**, el más grave de esta versión: desde la migración 006, **una instalación nueva no
  podía importar más de una identidad**. El índice único sobre `agent_id` con valor por defecto
  vacío chocaba en la segunda. Producción nunca lo vio —su importación es anterior— pero rompía la
  reconstrucción desde cero, es decir, el camino de recuperación. Lo encontró la prueba de diez
  agentes al primer intento.
- **ERR-065**: la cadena de la advertencia de «no caducar» se escribió con saltos de línea reales
  dentro del literal de `panel.js`, lo que dejó el panel entero sin JavaScript. Lo encontraron las
  nueve pruebas en navegador real fallando a la vez.

### Cambiado
- `correlation_id` guarda la operación a la que pertenece la llamada, y **NULL en una lectura**.
  Antes guardaba un valor aleatorio por lectura, que no correlacionaba nada. La columna conserva su
  nombre a propósito: renombrarla exige una migración que una versión anterior no sabe leer.
- El motivo de rechazo de un token vencido es **propio** («Authentication has expired.»), distinto
  de «is invalid.», para que un agente distinga «rota tu token» de «tu token está mal».

### Pendiente dentro de 1.7
- El **ensayo de recuperación de acceso administrativo** con un segundo administrador necesita
  ventana del owner y decidir quién es esa persona.

## [1.6.1] — 2026-12-13

Versión de **parche** que cierra 1.6.x contra el roadmap de producto 2.0 (D-64). No añade ninguna
herramienta MCP, no cambia el esquema de base y no cambia nada para Claude Code ni Codex.

**1.6.0 no debe instalarse**: lleva ERR-064.

### Corregido
- **ERR-064**: en 1.6.0 una contraseña equivocada dejaba la página de ingreso **muda**. La
  reescritura de `panel.js` mandó el mensaje a `#status`, que solo existe en el tablero, mientras
  que `login.html` tiene `#error`; el navegador lanzaba `Cannot set properties of null`. Es una
  regresión que 1.6.0 introdujo y que habría salido a producción. **La encontró la primera prueba en
  navegador real**, no una lectura del código.
- **ERR-062**: `admin-create` ya no esconde que el servicio tiene la base tomada. Nombra la causa y
  da los tres comandos —parar, crear, arrancar—. Negarle el detalle a quien ya es root en la máquina
  no le quita nada a un atacante y le cuesta una tarde a la única persona autorizada.

### Añadido
- **Seis pruebas en navegador real** (`tests/panel/test_panel_browser.py`): levantan la aplicación
  real en un oyente real y la manejan con Chromium. Cubren ingreso correcto y fallido, las
  propiedades de la cookie tal como las reporta el navegador, la rejilla de auditoría con su
  búsqueda, el token que se muestra una vez, y el cierre de sesión. El arnés de DOM falso se queda,
  ahora sabiendo lo que no puede ver.
- **Trazabilidad ejecutable de los 30 criterios del panel**
  (`tests/panel/test_gui_criteria_traceability.py`): mapea G01–G30 a las pruebas que los miden y
  comprueba que cada una existe, así que el mapa no puede quedarse obsoleto en silencio.
- `playwright` como dependencia **solo de desarrollo**. No entra en el wheel ni en el bundle.

### Cambiado
- **Registro de defectos reconciliado**: las 11 entradas que seguían diciendo «en corrección» o
  «encargado en la ronda 7/8/9/10» se verificaron contra el código una por una, cada una con su
  línea citada. Ninguna entrada conserva el estado de una ronda pasada.
- **`docs/UAT-CHECKLIST.md` reescrito para que no afirme de más**: ocho casillas estaban marcadas
  con la línea de evidencia en blanco. Ahora cada criterio separa la mitad de simulación de la de
  producción. El recuento honesto es 18 de 18 simuladas y **2 de 18 medidas contra ITFlow real**,
  con G5 saltado y G6 sin firmar.
- El roadmap de producto hasta 2.0 queda adoptado en `docs/ROADMAP-2.0.md` (D-64), y dos
  entregables de 1.6.x —el ensayo de recuperación y la segunda barrera del panel— se mueven a 2.0
  por decisión del owner (D-65).

## [1.6.0] — 2026-12-13

Versión **menor** sobre la línea 1.5, que sigue sin rollback. Construye las pantallas que 1.5.0
anunció y no tenía: la capacidad existía como API y no se podía alcanzar con el ratón.

### Añadido
- **Pantalla de identidades MCP**: listar con rol y alcances, acuñar —el token se muestra **una
  sola vez**, con el aviso de que no se volverá a ver—, revocar, y rotar la key de ITFlow por
  identidad.
- **Pantalla de configuración**: lo editable, editable; los techos duros, visibles y explicados como
  techos en vez de escondidos. Avisa **antes** de intentarlo de que cambiar la dirección de ITFlow
  obliga a reintroducir la API key, y dice por qué no hay botón de reiniciar el servicio.
- **Auditoría como tabla** con paginación y **búsqueda filtrada en el servidor**, no en el
  navegador: la tabla de auditoría crece sin límite y traérsela entera al cliente sería un panel que
  tarda un minuto en cargar. Las dos fuentes, administrativa y de operaciones, siguen separadas.

### Corregido
- **ERR-060**: `status` anunciaba `rollback-target-backup=available` mientras el instalador rechaza
  cualquier `rollback` por debajo de 1.5. Ahora dice lo que el respaldo es: material forense.
- **ERR-061**: `admin-create` aplanaba cualquier error a «invalid input» y dejaba a quien ya es root
  sin saber si falló la longitud o que las dos entradas no coincidían. Ahora lo dice.

## [1.5.0] — 2026-12-13

Versión **menor** y, por D-36, **sin rollback**: el instalador rechaza volver por debajo de 1.5.
**Todavía no está instalada en el servidor.** La red de seguridad del upgrade es la snapshot de
Proxmox más emitir tokens nuevos, no un comando.

### Añadido
- Almacén administrativo en SQLite: tablas `identities`, `admin_users`, `mcp_settings`,
  `mcp_secrets` y `admin_audit`. Los secretos **recuperables** se cifran con AES-GCM y clave
  `MCP_SECRET_KEY` del entorno, con HKDF por tipo de secreto; las huellas y los hashes de contraseña
  no se cifran, porque no son recuperables (D-39).
- Panel de administración bajo `MCP_GUI_ENABLED`, apagado por defecto: autenticación por formulario
  con scrypt, sesión en memoria con cookie firmada `HttpOnly` `Secure` `SameSite=Strict`, CSRF
  exigido en cabecera **y** cuerpo más comprobación de `Origin`, y bloqueo por intentos.
- Administración de usuarios del panel: listar, cambiar el correo, restablecer la contraseña —lo que
  cierra todas las sesiones de ese usuario— y ver su auditoría (D-61). **El panel no crea
  administradores**: el único camino es el subcomando `admin-create` del instalador (D-60).
- Acuñar y revocar identidades MCP desde el panel. El token se muestra **una sola vez**, en la
  respuesta de creación; solo se guarda su huella `sha256`, y el valor no vuelve a aparecer en
  ninguna respuesta, en `admin_audit` ni en un registro. Revocar surte efecto por recarga en
  caliente, sin reiniciar la unidad.
- Configuración editable desde el panel con techos duros: `MCP_READ_ONLY=true` en el entorno no se
  puede abrir, las allowlists solo pueden ser un subconjunto del entorno, y las redes admitidas no
  pueden quedar vacías ni exceder /16 o /48. Cambiar la dirección de ITFlow obliga a reintroducir la
  API key (D-40). El panel **no tiene validador propio**: reusa el del arranque, que es lo que
  garantiza que nunca guarda algo que impediría arrancar.
- Subcomando de rotación de `MCP_SECRET_KEY`: recifra los secretos en una transacción, de modo que
  siguen descifrándose y la clave anterior deja de servir.
- El `upgrade` **migra la configuración heredada a SQLite y la verifica**: cada identidad de
  `identities.toml` tiene que aparecer en la base con la misma huella y la API key descifrada tiene
  que coincidir con la del archivo. Si algo no cuadra, **la migración falla y 1.5 no se activa**.
  Los originales quedan intactos y renombrados a `.migrated`, para que el owner los borre a mano: el
  instalador no destruye lo que acaba de leer. Corre siempre, también con el panel apagado (D-35).
- El instalador **genera `MCP_SECRET_KEY`** si no existe, 32 bytes en base64, y la respeta si ya
  está. La clave nunca entra en la base, ni en un registro, ni en la salida del instalador.
- `itflow_health` informa de la **fuente activa** de la API key, de la dirección y del `Host`:
  `server.env` o la base. Cierra la pregunta «¿de dónde salió este valor?» sin entrar a la base.

### Cambiado
- El `rollback` a una versión **anterior a 1.5 se rechaza**, con un mensaje que lo explica. Antes lo
  permitiría y dejaría una base que 1.0.x no entiende. El respaldo previo al `upgrade` se sigue
  tomando, porque sirve para análisis forense y para reconstruir a mano.
- Al migrar, el instalador **anota `ITFLOW_BASE_URL` e `ITFLOW_HOST_HEADER` en `server.env`** en vez
  de dejarlas con aspecto de activas. No las borra: la semilla de arranque las necesita (D-45).
- Una escritura de configuración sigue la secuencia completa de la sección 9 del diseño: validar,
  `BEGIN IMMEDIATE`, escribir, auditar, `COMMIT`, recargar, y **comprobar que la generación activa es
  la esperada**. Si no lo es, el panel lo muestra como «hay cambios guardados sin cargar», nunca en
  silencio. Un cambio a la vez: la segunda pestaña recibe un conflicto explícito, no una mezcla.
- `cryptography` pasa de dependencia transitiva a directa (D-39). No entra ningún paquete nuevo en el
  árbol: el conjunto de `uv.lock` es idéntico al de 1.2.0.

### Sin resolver
- El panel **no muestra ningún contenido de ITFlow** (D-41), y esa invariante se prueba en los dos
  sentidos: una cookie del panel nunca autoriza `/mcp`, y un token Bearer nunca autoriza `/api/`.

## [1.2.0] — 2026-12-13

Versión **menor**: añade tres herramientas de credenciales, apagadas por defecto.

### Añadido
- `list_credentials`, `create_credential` y `update_credential`. Solo se registran si el operador
  configura `ITFLOW_DECRYPT_PASSWORD` o `ITFLOW_DECRYPT_PASSWORD_FILE`; sin esa configuración el
  servidor queda exactamente igual que antes y `itflow_health` informa que la función no está
  configurada. Las escrituras exigen rol `orchestrator` (D-52 a D-55).
- Generación de la contraseña **en el servidor** por defecto, 32 caracteres del alfabeto que las
  formas de acceso aceptan. Pasar una contraseña explícita es un modo aparte, y su descripción dice
  que ese valor ya pasó por el modelo, porque es verdad y callarlo sería vender una protección que
  no existe (D-54).

### Seguridad
- La entidad de credencial **no declara** los campos de contraseña ni de semilla OTP, y los descarta
  al validar la fila de ITFlow. El secreto de descifrado lo inyecta el cliente HTTP solo en los
  endpoints de credenciales, y cualquier valor que mande el llamante se descarta antes de construir
  la petición. En la auditoría el argumento solo se guarda hasheado (S-21).

### Qué NO entra aquí
- La **entrega** del secreto a un agente. No es una herramienta MCP y no puede serlo: el resultado
  de una herramienta es visible al modelo por definición. Será una ruta HTTP autenticada aparte,
  alcanzable solo por la identidad del broker (D-55). El cálculo del TOTP de seis dígitos (D-53)
  también queda fuera de esta versión.

## [1.1.3] — 2026-12-13

Corrección de **seguridad**. Instalación recomendada a cualquiera que use identidades con
`project_ids`.

### Corregido
- **Una lista explícita de proyectos en una identidad no restringía nada.** La excepción «el
  proyecto lo creó este MCP» se aplicaba también a una identidad que nombraba sus proyectos, así
  que una lista blanca dejaba de significar algo en cuanto el servidor creaba un proyecto. Medido
  en producción: una identidad con `project_ids = [2]` leyó todos los tickets del proyecto 1 y pasó
  la autorización de escritura sobre uno. Ahora la excepción solo alcanza a quien escribe
  `project_ids = []`, es decir a quien no reclama ningún proyecto propio (ERR-058, D-59).
- Una identidad restringida solo por `ticket_ids` ya no recibe proyectos completos. El punto 4 de
  la arquitectura lo afirmaba desde el principio y el código lo contradecía cuando el proyecto lo
  había creado el MCP.

### Qué puede cambiar para quien lo usa
- `None` y `[]` en `project_ids` **ya no son equivalentes**: `None` es «no declaro restricción de
  proyecto» y `[]` es «no reclamo ninguno, dame lo que cree el servidor». Las identidades con
  `project_ids = []` no cambian en nada.
- Una identidad con lista explícita pierde la posibilidad de crear un proyecto nuevo y trabajar en
  él. Acotar la excepción por identidad, que lo devolvería, queda como deuda declarada.

## [1.1.2] — 2026-12-12

### Corregido
- Los bloqueadores de `resolve_work_package` devolvían el id del contacto como cadena (`"44"`),
  así que comparar ese id contra un entero no casaba nunca. Ahora es un entero (ERR-056).

### Interno, y es lo importante de esta versión
- El doble de pruebas devuelve ahora **cadenas** en los escalares de toda lectura, incluidos los
  valores anidados, que es lo que hace ITFlow. Esa indulgencia del doble es la causa común de
  ERR-051 y de ERR-054, los dos encontrados a mano en producción y no por la suite. ERR-056 lo
  encontró el doble el mismo día que cambió, sin buscarlo.
- `as_itflow_id` vive ahora en `entities.py`. El mismo parser estaba escrito dos veces, en
  `tasks.py` y en `tickets.py`, por el mismo defecto.

## [1.1.1] — 2026-12-12

Versión de corrección de texto, sin cambio de comportamiento.

### Corregido
- La descripción del campo `phase_id` decía «the server cannot list phases», que es falso desde
  1.1.0: `get_project` las devuelve. La misma llamada se contradecía, porque la descripción de la
  herramienta ya remitía a `get_project`. Las dos descripciones ahora dicen dónde se leen las
  fases y que no se escriben desde el MCP (ERR-055, misma clase que ERR-053).

## [1.1.0] — 2026-12-12

Fases de proyecto. ITFlow organiza los tickets de un proyecto en fases, se crean en su interfaz y
no tienen endpoint propio, pero **la lectura del proyecto ya las devolvía** y nuestra entidad las
descartaba. Ahora se leen, y un paquete de trabajo se puede crear o mover directamente en su fase,
sin tocar la interfaz.

### Añadido
- `get_project` devuelve `phases`: `project_phase_id`, número, nombre, fechas, horas de
  presupuesto, cierre y las cuentas de tickets de la fase. Son de **solo lectura**: el MCP no crea,
  renombra, reordena ni borra una fase, porque ITFlow no expone ninguna escritura de fases.
  Cuando el llamante no ve todos los tickets del proyecto, la fase conserva su id y su nombre pero
  pierde sus cuentas, por la misma razón por la que ya se oculta `stats`.
- `create_work_package` y `update_work_package` aceptan `phase_id`. En la actualización, `0` saca
  al ticket de su fase; omitirlo deja la fase que tenga. La verificación compara la fase como un
  campo más, así que una fase que ITFlow no guardara aparecería como `phase_id: ITFlow stored a
  different value`.
- La fase viaja en las lecturas que ya existían: `get_ticket` y `list_project_tickets` incluyen
  `ticket_project_phase_id`.

### Notas de contrato
- El MCP **no valida** que la fase pertenezca al proyecto: ITFlow ya lo hace y rechaza la petición
  sin escribir nada, y replicarlo exigiría una lista de fases que puede cambiar entre la lectura y
  la escritura. Una fase ajena al proyecto devuelve `upstream_rejected` con
  `verification: not_applicable`; el mensaje concreto de ITFlow no se reenvía, como en cualquier
  otro rechazo de escritura.
- El doble de pruebas marcaba `ticket_project_phase_id` como «no modelado» en las escrituras de
  ticket. Ahora lo modela, con la validación de pertenencia de `tickets/ticket_model.php:117-134`,
  que es lo que permite probar el rechazo.

## [1.0.3] — 2026-12-12

Versión de corrección. Los tres defectos que arregla los encontró **usar el MCP para gestionar su
propio desarrollo en ITFlow**, no la batería de pruebas, y dos de ellos existían por la misma
causa que ERR-051: el doble de pruebas era más indulgente que ITFlow.

### Corregido
- La verificación de `complete_task` **no podía confirmar nunca**. ITFlow responde una lectura con
  todos los escalares como cadenas, así que comparar `ticket_reply_ticket_id` contra un entero
  nunca casaba: cada compleción correcta devolvía `verification: pending` con dos avisos de
  «ITFlow stored a different value». Lo grave no era el aviso, sino que una discrepancia real se
  leía exactamente igual que una escritura correcta: el instrumento no medía. `_as_id` parsea un
  identificador venga como entero o como cadena (ERR-054).
- Las descripciones de `create_work_package` y `update_work_package` decían «MCP references are
  retained», que invita al llamante a escribir una referencia que el servidor borra. Lo que se
  conserva es la que **el servidor** añade; una escrita por el llamante se elimina, y eso es
  deliberado, porque esa cadena es como el MCP reencuentra su propia escritura para verificarla.
  Ahora lo dicen así (ERR-053).

### Mitigado, no resuelto
- El ejecutor de migraciones parte el SQL por `;` y ejecuta cada trozo, así que un cuerpo de
  trigger, un bloque `BEGIN`/`END` o un `;` dentro de un literal no sobrevive. Hoy no rompe nada:
  las tres migraciones son DDL plano. `executescript` no es la salida, porque hace COMMIT de la
  transacción pendiente y deshace el `BEGIN IMMEDIATE` del que depende la atomicidad. El límite
  queda escrito donde está el código y una prueba guardiana falla nombrando el fichero y el
  motivo, en vez de las 340 pruebas en cascada que costó descubrirlo. El arreglo real —un partidor
  que respete literales y bloques— queda para la ronda que de verdad necesite un trigger (ERR-052).

### Sin cambios, y a propósito
- El borrado silencioso de una referencia escrita por el llamante **se queda como está**. Se
  evaluó añadir un aviso y rechazar la llamada; ninguna de las dos entra. El aviso no tiene canal:
  el borrado ocurre dentro de validadores de pydantic, antes de que exista un resultado donde
  ponerlo, y dárselo implicaría cambiar la forma del contrato de entrada. Y rechazar rompería un
  contrato **deliberado y con pruebas propias** que exigen que una llamada con una referencia del
  llamante tenga éxito con el texto limpio. El arquitecto había recomendado el aviso tras
  tropezar dos veces con el defecto; al medir el costo, retiró la recomendación.

### Pendiente, declarado
- Que el fake de pruebas devuelva cadenas como ITFlow. Es la causa estructural de ERR-054 y de la
  mitad de ERR-051, y la deuda más rentable abierta: toca el doble que usan 1083 pruebas y
  probablemente rompa decenas de golpe, y cada rotura es un sitio donde hoy se mide con una regla
  que no existe en producción.

## [1.0.2] — 2026-12-12

Versión de corrección, y la más importante de las tres. Arregla **ERR-051**: en producción, desde
la primera instalación, **ningún intento denegado se auditaba**.

### Corregido
- `C15Runner` envuelve al runner real en todos los despliegues y no implementaba `audit_refusal`,
  así que los cuatro caminos de rechazo del envoltorio de herramientas —identidad desconocida, rol
  insuficiente, mutación en modo solo lectura y argumentos inválidos— morían con un
  `AttributeError`. El rechazo era correcto, pero **no dejaba fila de auditoría** y el cliente
  recibía `Error executing tool X` en lugar de un `forbidden` con su código (ERR-051).
- `audit_refusal` pasa a formar parte del protocolo `Runner` y se eliminan los cuatro
  `cast(Any, app.runner)` que cegaban a mypy. Cualquier implementación incompleta, envoltorios
  futuros incluidos, ahora falla la comprobación de tipos.
- El fixture de pruebas envuelve con `C15Runner` igual que `__main__`: las 1079 pruebas corrían
  contra un `OperationRunner` desnudo, un cableado que producción nunca usa. Esa divergencia es la
  razón de fondo por la que el defecto llegó al servidor.

### Operación
- 1.0.2 instalada en el LXC de producción (`release-b05132f9f56b22fd`), con respaldo previo. Medido
  ahí: una escritura en modo solo lectura devuelve `forbidden` y **deja fila de auditoría**, que es
  lo que no ocurría. Nada se escribió ni se reservó.
- Identidad `claude-orchestrator` creada a petición del owner: `client_ids = [1]`,
  `project_ids = []`, de modo que solo alcanza los proyectos que el propio MCP cree. Su token está
  en `/root/mcp-tokens.txt`. La escritura sigue deshabilitada.


### Documentación
- `docs/GUI-1.5.md`: definición del **panel de administración de la versión 1.5**, aprobada por el
  owner en sus tres ejes (administración completa, raíz del mismo hostname, formulario con sesión) y
  **sin construir**. Trae el riesgo de esa combinación escrito sin adornos, los techos que el panel
  no podrá levantar y los criterios de aceptación. Reescrita el mismo día con las respuestas del
  owner a las cuatro preguntas abiertas, que añadieron alcance: usuarios del panel además de
  identidades MCP, configuración de ITFlow editable entera, migración de TOML a SQLite sin rollback,
  y cifrado en reposo de los secretos recuperables. 30 criterios G01–G30. Decisiones **D-28 a D-41**,
  con D-30 sustituida y D-33 enmendada el mismo día.

## [1.0.1] — 2026-12-12

Versión de corrección. No cambia ninguna herramienta, ningún endpoint ni ningún contrato: los dos
arreglos son de **diagnóstico**, que es justo lo que faltaba cuando el owner leyó datos reales por
primera vez. Nada de lo que 1.0.0 hacía deja de hacerse, y el alcance sigue siendo el de la
definición v0.1.

### Corregido
- Un listado que el filtro de alcance vacía ya no es indistinguible de un ITFlow sin datos, y el
  listado sigue sin insinuar nada: `itflow_health` publica `effective_client_ids`, el alcance de
  cliente de la propia identidad cruzado con la allowlist global, y
  `scope_narrowed_to_projects_or_tickets` (ERR-049). El listado permanece **byte a byte idéntico**
  haya o no filas fuera de alcance, que es la garantía que las pruebas compartidas de lectura
  exigen y que un primer intento de advertir en el propio listado violaba.
- `itflow_health` separa «alcanzable» de «autorizada»: publica `reads_authorized` aparte de
  `itflow_available`, y advierte cuando todos los endpoints comprobados responden `denied`, que es
  lo que se vería con una clave de API inválida o caducada (ERR-050).

### Operación
- Alcance de lectura del LXC de producción ampliado al cliente 1, aprobado por el owner y anotado
  con sus mediciones en `docs/INSTALL-APPROVAL.md`. `MCP_READ_ONLY` sigue en `true`.
- 1.0.1 instalada en el LXC de producción el mismo día (`release-069568e86ed9af86`), con respaldo
  previo y los dos arreglos comprobados en producción. La sesión de Claude Code siguió conectada
  durante el upgrade, sin reconfigurar nada.
- Token Bearer de `codex-reader` rotado a petición del owner: el nuevo queda en
  `/root/mcp-tokens.txt` (`0600`) para que él lo pegue en Codex, y el anterior está revocado
  (devuelve 401, comprobado). El de `claude-reader` no se tocó. Sigue pendiente rotar la API key de
  ITFlow, que solo puede emitirse desde la interfaz de ITFlow.

## [1.0.0] — 2026-12-12

Primera versión publicada e instalada. El alcance es el de la definición v0.1, completo: las
26 herramientas, identidades y roles, idempotencia, auditoría, los dos transportes, el
instalador idempotente y el despliegue TLS en LAN. Se publica como 1.0.0 y no como 0.1.0 por
decisión del owner (D-26); lo que la definición ponía en v0.2 y v0.3 pasa a 1.1 y 1.2 y no
está construido.

Añadido en esta versión, además de todo lo que sigue:

- `docs/GUIA-PASO-A-PASO.md`: la guía de instalación y uso para quien no sabe qué es un MCP,
  con sus comandos verificados por una prueba de contrato contra el argparse real.
- `CHANGELOG.md` pasa a la raíz del repositorio, donde lo pedía la sección 10 de la definición.
- Se corrige la redacción de D-25: la clave privada del certificado queda `USER:USER 0600`, que
  es lo que se programó y lo que se midió en el servidor, no `root:USER 0640`.

### Añadido
- Lista de tareas, plan de gestión, changelog y registro de errores (0.0).
- `vault/` para credenciales locales, excluido de git (0.0).
- ADR-001 y contrato de la API de ITFlow 26.12.9, verificados contra el código fuente (0.1).
- Contratos de código, arquitectura, modelo de seguridad y reglas para agentes (0.2).
- `MCP_BIND` admite una dirección privada concreta (RFC 1918 o ULA) con TLS (`MCP_TLS_CERT_FILE`, `MCP_TLS_KEY_FILE`) y `MCP_ALLOWED_HOSTS` explícito; nuevo S-13 y decisión D-16 (0.2c).
- Cliente HTTP de ITFlow: una sola petición por escritura, reintentos solo en lecturas, tope de tiempo total y paginación segura (1.1).
- Avisos (`warnings`) en `ToolResult` y `ReadOutcome`; `VerifiedEntity` con `verified` y `warnings`: una escritura confirmada pero distinta de lo pedido queda `pending` con avisos fijos, que se guardan y se repiten igual tras reiniciar (0.2e).
- Finales de línea LF en todo el repositorio, para que los scripts funcionen en Linux (0.2c).
- `MCP_ALLOWED_SOURCES`: filtro de direcciones de origen, obligatorio fuera de loopback; `MCP_BIND` rechaza IPv4 entre corchetes y guarda el IPv6 sin ellos; nuevo S-14 y decisión D-17 (0.2d).
- Identidad, permisos, registro de operaciones sin duplicados, recuperación tras caídas y auditoría (1.2).
- ITFlow simulado, fiel al código PHP de 26.12.9, con fallos provocables y comprobación de que nada llega a un cliente (1.4).
- Servidor MCP por stdio y HTTP con TLS, filtro de equipos permitidos, registro automático de herramientas, apagado ordenado e `itflow_health` (1.3).
- Banco de pruebas común para las herramientas, con 38 variantes defectuosas que demuestran que detecta los fallos; el presupuesto simulado se redondea como en ITFlow (2.0).
- El banco de pruebas también altera números con decimales y distingue sus propios fallos de los de la herramienta (2.0c).
- Una operación de varios pasos nunca responde «hecho» con el elemento de un paso anterior, y los avisos fijos no se pierden por el límite de diez (0.2f).
- El banco de pruebas comprueba en todas las herramientas que las respuestas de escritura no muestran datos de otros clientes, que repetir una edición tras perder la respuesta funciona y que `destructiveHint` es correcto (2.0d).
- Herramientas de tareas, aprobaciones y cierre: `list_tasks`, `create_task`, `update_task`, `complete_task`, `request_approval`, `get_approval_status` y `prepare_project_closure`. Ninguna puede aprobar, rechazar ni saltarse una aprobación (2.3).
- Herramientas de clientes y proyectos: `list_clients`, `list_projects`, `get_project`, `list_project_tickets`, `get_project_status`, `create_project`, `update_project` y `apply_project_template`, sin mostrar datos de otros clientes (2.1).
- Herramientas de documentos: `list_documents`, `create_document` y `update_document`. Se crean y editan solo documentos internos, sin imágenes ni HTML con atributos, que podrían cargar direcciones externas al abrirlos (2.4).
- Herramientas de tickets y notas: `get_ticket`, `create_work_package`, `update_work_package`, `add_internal_note`, `log_work`, `report_blocker` y `resolve_work_package`, sin ningún mensaje a clientes ni a personas en copia (2.2).
- Pruebas de aceptación A01–A18 de todo el servidor contra el ITFlow simulado, con trabajos completos y varias identidades (3.1).
- Composición real del servidor: cliente, identidad, permisos, operaciones y base de datos se construyen y se cierran en orden, sin contactar ITFlow al arrancar (1.3).
- Parada ordenada en stdio aunque el cliente siga conectado; un segundo aviso cierra de inmediato (1.3).
- `check` valida la configuración y la base de datos sin contactar ITFlow; C-15 comprueba una vez los endpoints de 26.12 antes de la primera escritura, con límite de 2 s (1.3).
- `itflow_health` responde en 10 s como máximo, distingue un ITFlow inalcanzable de uno que responde con error, y marca como no comprobado lo que no llegó a consultar (1.3).
- El filtro de direcciones de origen cubre todo tipo de conexión, rechaza WebSocket y limita sus propios avisos en el registro (1.3).
- Ningún error conserva la clave de ITFlow en su cadena interna (1.3).
- Una respuesta solo dice «no sé si se escribió» cuando de verdad pudo haberse enviado; si nada salió, el error es reintentable con el mismo identificador (3.1b).
- Una invocación deja exactamente una fila de auditoría, y un rechazo que no se pudo auditar se informa en vez de pasar en silencio (3.1b).
- La retención diaria ya no bloquea llamadas, sobrevive a un error de SQLite y vacía el atraso (3.1b).
- Los límites de llamadas a ITFlow valen para todo el proceso y la lectura se corta en el tope, con un margen de un solo trozo de transporte (3.1b).
- Un rechazo en la puerta de autenticación HTTP deja un registro redactado, con tope por proceso (3.1b).
- El MCP llama a ITFlow por loopback: se acepta HTTP sin TLS solo si la dirección es de loopback, `localhost` se convierte a `127.0.0.1` al leer la configuración, y la cabecera `Host` del sitio es obligatoria y se valida (3.1c, D-20).
- Un oyente de red no arranca sin certificado y clave legibles, y nunca genera uno autofirmado como respaldo (3.1c, D-21).
- `itflow_health` informa por qué ruta llegó, sin mostrar la clave (3.1c).
- El proyecto se licencia bajo AGPL-3.0-or-later, con el copyright del owner, la sección de licencia en el README y `THIRD-PARTY-NOTICES.md` con las licencias del cierre completo de dependencias leídas de los metadatos instalados (D-22).
- El certificado del MCP pasa a ser un certificado de origen de Cloudflare de 730 días, colocado por el owner: se retiran certbot, el token de Cloudflare, el gancho de renovación y el subcomando `renew`; `status` y `check` informan la caducidad (D-23).
- `PROJECT.md`: entregable de la sección 10 de la definición. Índice del proyecto, qué hace y qué no hace v0.1, estado y mapa de documentos.
- Hermes no se declara cliente soportado en v0.1: A16 se valida con Claude Code y Codex (D-24).
- `docs/UAT-CHECKLIST.md`: el plan de UAT ordenado para que el owner lo ejecute y lo marque, con las casillas de G5 y G6 y un registro de fallos.
- El instalador de despliegue queda aceptado tras revisión independiente: `deploy/mcp_deploy.py`, `deploy/assemble-release.sh`, el arnés de pruebas en vivo y `docs/RUNBOOK.md` (1.4c).
- El árbol TLS del servicio vive en `/etc/miautrix-itflow-mcp/tls`, con padre de root, y no en el estado escribible por la cuenta del servicio (D-25, ERR-033).
- Las rotaciones TLS son atómicas por generación y el symlink `current` se publica con un solo `os.replace`, así que nunca existe en disco un par desparejado (1.4c).
- Se eliminó el acuse de arranque entre instalador y servicio: la guardia compara la unidad en disco con la versión enlazada y el esquema de la base con el que espera esa versión, y `start` es idempotente (ERR-034).
- Una reversión nunca poda la generación que acaba de restaurar, y el resumen del `upgrade` describe el estado leído después de la sonda de salud, no una muestra anterior (ERR-039, ERR-040, ERR-041).
- Las claves privadas se sobrescriben en su propio inodo antes de desvincularlas, y el instalador no sigue enlaces ni vuelve a resolver rutas en directorios que el servicio puede cambiar (ERR-036, O_NOFOLLOW y `fstat`).
- Primera instalación en el servidor del owner (LXC 10.11.1.30, Debian 13.8, Python 3.13.5): modo LAN con TLS sobre `10.11.1.30:8765`, `MCP_READ_ONLY=true`, aislamiento verificado dentro del namespace real del servicio y `itflow_health` con los seis endpoints de lectura disponibles.
- `set-network --bind` ya no se cae cuando faltan los PEM y acepta un certificado cuyo SAN cubra el nombre público, no solo la IP: es lo que exige el certificado de origen de D-23 (ERR-042, ERR-043).
- Las instrucciones de Codex pasan a `--bearer-token-env-var` y exigen que `CODEX_CA_CERTIFICATE` y la variable del token existan en el ámbito `User` de Windows, no definidas con `$env:` en una ventana: el proceso que abre la conexión no hereda ese entorno y el síntoma era un fallo de TLS con el servidor ya registrado (ERR-044).
- El MCP se publica por un túnel de Cloudflare en `https://mcp-flow.miautrix.tech/mcp`, sin puerto y con certificado público: ningún cliente necesita configuración de confianza. Se revierte la regla de no exponerlo a internet y se abandona la confianza por proceso de D-23, porque Codex en Windows no puede aplicarla (D-27, ERR-045). El costo queda escrito en S-16 de SECURITY.md.
- Nuevo riesgo documentado: la protección de bots de Cloudflare rechaza clientes legítimos por su *user agent*; medido, `Python-urllib` recibe 403 y `curl` y `node` 200 (ERR-046).
- El token de Codex se configura como cabecera en `config.toml` y no por variable de entorno: la instalación MSIX de Windows no recibe las variables de usuario nuevas, así que el proceso arrancaba sin el token (ERR-047).
- Primeros clientes conectados contra el servidor real: Claude Code reporta `Connected` y Codex expone las 26 herramientas en sesión, con `itflow_health` confirmando ITFlow accesible en solo lectura. Es evidencia para A01 y para la mitad de lectura de A16.
