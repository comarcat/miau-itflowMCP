# Checklist de UAT para el owner

Versión para marcar mientras ejecuta. Los criterios de aceptación completos están en
[UAT.md](UAT.md); este documento no los cambia, los ordena para trabajar.

**Cómo usarlo.** Marque `[x]` solo cuando tenga la evidencia pegada en la línea de abajo.
Un caso sin evidencia no está aprobado, aunque haya funcionado. Si algo falla, marque
`[!]`, anote qué pasó y **no siga a la etapa siguiente** si la etapa tenía un gate.

**Regla que no cambia:** cualquier fallo en A02–A15, A17 o A18 bloquea producción. A16 se
valida solo con Claude Code y Codex (D-24).

---

## Cada criterio tiene dos mitades, y conviene no confundirlas

Reconciliado el **2026-12-13** para 1.6.x. Hasta esa fecha ocho casillas estaban marcadas
`[x]` con la línea de evidencia **en blanco**, que es exactamente lo que el roadmap prohíbe.
La causa no era que faltara la evidencia: era que vivía en dos documentos que no se citaban.

| Mitad | Dónde está | Qué puede probar |
|---|---|---|
| **Simulación** | `tests/acceptance/test_acceptance.py`, resumida en [`tests/acceptance/REPORT.md`](../tests/acceptance/REPORT.md) | El servidor real sobre HTTP, identidades Bearer, la pila de política/runner/cliente/SQLite. ITFlow es un doble en memoria |
| **Producción** | esta lista, y el registro de [INSTALL-APPROVAL.md](INSTALL-APPROVAL.md) | ITFlow de verdad: su UI, sus permisos, sus IDs de estado, sus notificaciones |

**La simulación no puede probar la producción.** Un criterio con su prueba automática en verde
y la columna de producción vacía **no está aceptado**: está a medias, y así se marca aquí.

---

## Etapa 1 — Simulación

- [x] **Suite completa en verde** — cubre A01 a A18 en simulación
  - Comando: `uv run pytest -q -p no:cacheprovider`
  - Resultado: **1180 passed, 17 skipped** · Commit: `f5aa489` · Fecha: `2026-12-13`
  - Las 17 omisiones son todas por rutas, symlinks y señales POSIX ejecutando en un host
    Windows; **ninguna** se omite por falta de una dependencia. Declaradas, no escondidas
  - Mapa criterio → prueba: `tests/acceptance/REPORT.md`, tabla «Acceptance coverage»

---

## Etapa 2 — Solo lectura en producción

Entrada: MCP instalado con `MCP_READ_ONLY=true`, allowlists revisadas, ITFlow 26.12.9.
**Ninguna mutación en esta etapa.** Si algo intenta escribir, deténgase.

- [x] **A01 · Conexión y descubrimiento** — un cliente aprobado lista las herramientas y
  hace lecturas autorizadas; en la salida no aparece ningún secreto
  - Evidencia: instalación del 2026-12-12, `INSTALL-APPROVAL.md` §«Instalación ejecutada»:
    **26 herramientas expuestas**, `itflow_health` con `itflow_available: true`, los seis
    endpoints de lectura disponibles y `read_only: true`
  - Simulación: `test_A01_http_bearer_discovery_and_scoped_read`
- [ ] **A12 · Seguridad de lectura** — acceso cruzado a otro cliente o proyecto rechazado,
  y las herramientas prohibidas no están disponibles
  - Simulación: **cubierta**, tres pruebas —
    `test_A12_all_published_tools_reject_unauthenticated_and_unauthorized_use`,
    `test_A12_hidden_document_update_matches_missing`,
    `test_A12_malformed_entity_row_is_internal_without_echoing_content`
  - Producción: **falta**. Nadie ha intentado leer un cliente ajeno contra el ITFlow real
  - Lo más cerca que hay: el rechazo auditado del 2026-12-12 (fila 21, `claude-reader ·
    create_work_package · denied · forbidden`), que prueba el rechazo **por rol**, no el
    cruce entre clientes
- [x] **LAN-1 · TLS válido** — con la raíz Origin confiada **solo en el proceso cliente**,
  `https://mcp-flow.miautrix.tech:8765/healthz` responde `{"status":"ok"}`
  - Evidencia: `INSTALL-APPROVAL.md`, fila «Pruebas de red» del 2026-12-12: `/healthz` **200**
    desde origen permitido con la raíz Origin por proceso
- [!] **LAN-1b · La raíz no quedó global** — el mismo `curl` **sin** `--cacert` falla con
  código 60. Que falle es la prueba de que no amplió la confianza del equipo
  - **FALLA. Medido el 2026-12-13**, al volver a levantar el caso: `curl` sin `--cacert`,
    resuelto a `10.11.1.30`, devuelve **200 con salida 0**, no el código 60
  - Causa: `/usr/local/share/ca-certificates/cloudflare-origin-rsa.crt`, puesto el 2026-12-12 a
    las 15:39 y enlazado al paquete del sistema a las 15:40. **La raíz sí quedó global** en el LXC
  - Registrado como **S-24**, con su mitigación. Nada del MCP la necesita
  - **Esto es lo que pasa por marcar una casilla sin anotar la medición:** el caso existía
    precisamente para encontrar esto, y marcado en falso lo escondió durante un día
- [x] **LAN-2 · Sin token** — una solicitud a `/mcp` sin bearer devuelve **401**
  - Evidencia: `INSTALL-APPROVAL.md`, fila «Pruebas de red» del 2026-12-12: **401 sin token**
- [x] **LAN-3 · Origen no permitido** — desde una IP fuera de `MCP_ALLOWED_SOURCES`, con
  token válido, devuelve **403**
  - Evidencia: `INSTALL-APPROVAL.md`, fila «Pruebas de red» del 2026-12-12: **403 con token
    válido desde origen no permitido**
- [x] **LAN-4 · Escucha acotada** — `sudo ss -lntp` muestra el puerto 8765 en la IP
  explícita; **no** en `0.0.0.0` ni `[::]`
  - Evidencia: `INSTALL-APPROVAL.md`, fila «Pruebas de red» del 2026-12-12: «oyente solo en la
    IP configurada»; y del arranque, `uvicorn escuchando en https://10.11.1.30:8765`

---

## Etapa 3 — Respaldo de ITFlow · **Gate G5**

Nada de esta etapa lo hace el MCP. Es su respaldo y su autorización.

- [x] Respaldo de ITFlow terminado — fecha, alcance y ubicación protegida
  - Evidencia: declarado por el owner el 2026-12-12 al autorizar la escritura («el respaldo de
    ITFlow ya esta hecho»). **Declarado, no verificado por el arquitecto**
- [ ] Respaldo **verificado y restaurable** — no basta con que el archivo exista
  - **Nunca se ejercitó.** Es la misma brecha que RG08 y la que el owner movió a 2.0 el
    2026-12-13 (D-65)
- [ ] El respaldo de ITFlow es distinguible del respaldo SQLite del MCP
  - Sin evidencia
- [ ] Instalación de prueba y vuelta atrás del MCP aprobadas
  - La instalación de prueba sí: LXC desechable, 20 de 20 ciclos. **La vuelta atrás ya no
    existe** desde 1.5 por D-36; la red de seguridad es la snapshot de Proxmox
- [!] **G5 — autorizo escrituras únicamente en el proyecto piloto**
  - **El gate se saltó, y está escrito.** El 2026-12-12 la escritura se habilitó **sin** acotar
    la identidad a un proyecto piloto: `claude-orchestrator` tiene `project_ids = []` y alcanza
    los proyectos que el propio MCP crea. `INSTALL-APPROVAL.md` lo dice en la línea «el punto 1
    … **sigue pendiente**». El acotamiento real que hubo fue **por cliente** (`[1]`), no por
    proyecto

> El gate G5 existía para que la primera escritura no pudiera tocar nada fuera de un proyecto
> de pruebas. Se cambió por un techo de cliente, que es más ancho. No hubo daño, y el
> procedimiento no se siguió: esto es lo que 1.6.x tenía que dejar de esconder.

---

## Etapa 4 — Escrituras en el proyecto piloto

Ventana autorizada, identidades limitadas al proyecto piloto, sin contactos. Verifique
cada escritura **leyéndola en la UI de ITFlow**, no en la respuesta del MCP.

- [x] **A02 · Proyecto** — proyecto piloto visible en la UI, alcance y fechas correctos
  - ID en ITFlow: **`project_id = 1`, `PRJ-1`, `miau-itflowMCP`, cliente 1**
  - Operación: `create_project`, `operation_id = miau-itflowMCP-create-20261212`,
    `ok: true`, `verification: verified`, referencia `MCP-REF:49e7361b91d4734f`
  - Auditoría: fila 18, `claude-orchestrator · create_project · succeeded`
  - Simulación: `test_A02_internal_project_end_to_end_story_covers_A02_to_A09`
- [ ] **A03 · WBS y tareas** — dos tickets vinculados y tareas en orden, visibles
  - Simulación: cubierta por la historia A02–A09
  - Producción: hay paquetes de trabajo reales en PRJ-1 (MST-3 entre ellos), **sin
    verificación anotada contra la UI ni captura**. IDs: `__________` · Captura: `__________`
- [x] **A04 · Actualización** — un campo permitido cambia y se verifica releyendo
  - **Medido el 2026-12-13 contra el ITFlow real**, por el servidor recién actualizado a 1.6.1
  - Operación: `update_work_package` sobre MST-3 (ticket 7), `operation_id =
    mst3-uat-state-20261213-161`, campo `details`, con `expected_updated_at` para control de
    concurrencia. Respuesta `ok: true`, **`verification: verified`**
  - Antes: `ticket_updated_at = 2026-12-12 20:03:46` → Después: `2026-12-13 19:25:31`
  - Auditoría: fila 203, `claude-pm · update_work_package · succeeded`, 38 ms, acotada
    correctamente a cliente 1, proyecto 1, ticket 7
  - El estado **no se tocó**: sigue en `New`. Por D-62 el cierre es del owner
- [x] **A10 · Repetición sin duplicar** — reenviar la misma operación no escribe dos veces
  - **Medido el 2026-12-13**, aprovechando A04: repetí `update_work_package` con el **mismo**
    `operation_id`. Devolvió el resultado guardado con `verification: verified` **sin volver a
    escribir**
  - Las tres pruebas de que no hubo segundo POST: `ticket_updated_at` **no se movió** de
    `19:25:31` —ITFlow lo habría subido—, `operations` tiene **una** fila, y `operation_steps`
    tiene **un** paso `update_ticket · succeeded`
  - La auditoría sí tiene dos filas, 203 y 204, y debe tenerlas: audita cada **llamada**, no cada
    POST. Confundir las dos cosas es el error que haría parecer esto un duplicado
- [ ] **A05 · Nota y horas** — nota **interna**, duración correcta, **sin correo público**
  - Simulación: cubierta, incluido que no hay evento de contacto con el cliente
  - Producción: hay notas internas reales publicadas en MST-3. **Falta** la verificación de
    que no salió ningún correo. Captura: `__________` · Verificación de correo: `__________`
- [ ] **A06 · Bloqueo** — causa y acción registradas, estado según el mapeo
  - Simulación: cubierta. Producción: ID `__________` · Captura: `__________`
- [ ] **A07 · Gate** — pendiente impide completar; usted aprueba **en la UI** y entonces sí
  - Simulación: cubierta. Producción: estado antes `__________` → después `__________`
  - Recuerde: el agente **no** aprueba este gate. Solo usted (D-62)
- [ ] **A08 · Documento** — documento interno ligado al ticket; la versión previa se conserva
  - Simulación: cubierta. Producción: captura e historial `__________`
- [ ] **A16 · Clientes** — en **Claude Code** y **Codex**: una lectura, una escritura
  permitida por rol, y una escritura **prohibida** por rol que debe ser rechazada
  - Simulación: `test_A16_sdk_and_raw_json_rpc_work_for_each_role`, los cuatro roles
  - Producción: la mitad de **rechazo** ya ocurrió y quedó auditada (fila 21,
    `claude-reader · create_work_package · denied · forbidden`)
  - Falta: Claude Code `__________` · Codex `__________` con lectura y escritura permitida
  - Hermes: fuera de v0.1 por D-24, no se prueba
- [ ] **A18 · Privacidad** — tras A05 y A08, nada quedó público ni cruzado entre clientes
  - Simulación: `test_A18_privacy_notifications_and_audit_redaction` — ni tokens, ni la API
    key, ni texto ajeno aparecen en registros ni en auditoría
  - Producción: **falta**, y depende de que A05 y A08 se cierren primero

- [ ] **Cierre de la ventana** — `MCP_READ_ONLY=true` restaurado y servicio confirmado
  - **No aplica hoy:** la escritura está habilitada de forma permanente desde el 2026-12-12 por
    orden del owner. No hay ventana que cerrar. Si alguna vez se vuelve a solo lectura, aquí va

> Un POST exitoso **no** es una aprobación humana ni un cierre.

---

## Etapa 5 — Progreso y cierre humano

- [ ] **A09 · Progreso** — coincide con la UI y distingue tareas de tickets
  - Simulación: cubierta por la historia A02–A09. Producción: `__________`
- [ ] **A14 · Cierre** — el trabajo pendiente bloquea la preparación; el cierre lo hace
  usted en la UI y se ve
  - Simulación: `test_A14_closure_changes_from_blocked_to_ready_after_work_finishes`
  - Producción: `__________`. Por D-62 el cierre es suyo y de nadie más

---

## Criterios que solo tienen mitad de simulación

Estos no tienen fila propia arriba porque no hay nada que usted haga a mano: son propiedades
internas del servidor. Se anotan para que nadie los dé por probados en producción.

| Criterio | Prueba | Lo que la simulación **no** prueba |
|---|---|---|
| A11 · respuesta perdida | `test_A11_lost_write_answer_reconciles_without_reposting` | Pérdida de respuesta en la red real |
| A13 · errores del proveedor | `test_A13_every_upstream_endpoint_handles_error_shapes_without_leaking_body` | Las respuestas reales de ITFlow y de Cloudflare |
| A15 · reinicio del proceso | `test_A15_process_restart_reconciles_write_applied_before_crash` | Recuperación real de proceso y almacenamiento |
| A17 · concurrencia | `test_A17_concurrent_same_operation_is_applied_once` | Concurrencia entre varios procesos o máquinas |

**A17 y A15 son los dos que más incomodan.** El roadmap exige para 1.6.x validar la concurrencia
de escritura y la recuperación con agentes reales, y eso sigue sin hacerse.

---

## Gate G6 — decisión del owner

- [ ] **Acepto el UAT** · Fecha: `__________`
- [ ] **Autorizo producción** · Fecha: `__________`
- [ ] Casos fallidos pendientes de corrección: `_________________________________________`

> G6 no amplía alcances, no autoriza que el MCP apruebe gates, y no elimina la revisión
> humana del cierre.

**Nota honesta sobre el orden.** El sistema lleva en producción desde el 2026-12-12 y escribe
en ITFlow desde ese mismo día, con G6 sin firmar. Se autorizó caso por caso, en mensajes que
están todos citados en `INSTALL-APPROVAL.md`, pero no por este gate. No se arregla marcando
casillas hacia atrás.

---

## Recuento al 2026-12-13

| | Simulación | Producción |
|---|---|---|
| A01–A18 cubiertos | **18 de 18** | **4 de 18** (A01, A02, A04, A10) |
| LAN-1 a LAN-4 | no aplica | **3 de 4**, y LAN-1b **falla** (S-24) |
| Gates | — | **G5 saltado, G6 sin firmar** |

---

## Registro de fallos

| Caso | Qué pasó | Fecha | Estado |
|---|---|---|---|
| G5 | La escritura se habilitó con techo por cliente en vez de por proyecto piloto | 2026-12-12 | Aceptado por el owner en el mismo mensaje que autorizó la escritura |
| LAN-1b | Marcado como aprobado sin medir. Al medirlo, **falla**: la raíz Origin quedó en el almacén del sistema del LXC | 2026-12-13 | **Abierto** como S-24. Mitigación escrita, pendiente de aprobación del owner |
| A01–A12, A02 | Ocho casillas marcadas `[x]` con la evidencia en blanco | hasta 2026-12-13 | Reconciliado en este documento |
