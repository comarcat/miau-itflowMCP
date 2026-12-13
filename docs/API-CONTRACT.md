# Contrato de la API de ITFlow

Objetivo: ITFlow **26.12.9**, commit `3086ada`. Extraído del código fuente el 2026-12-10. Las referencias `archivo:línea` son relativas a la raíz de ITFlow.

**Estado de verificación:** verificado **en código** con una segunda revisión independiente, no en vivo. La instancia del owner se actualizó el 2026-12-10 a 26.12.9 (`3086ada`, base 4.6.7), la misma versión de este contrato. En ella solo se han probado lecturas.

## 1. Reglas comunes

| Tema | Comportamiento |
|---|---|
| Base | `{ITFLOW_BASE_URL}/api/v1/` |
| Autenticación | Cabecera `X-API-Key` (única forma que usa el MCP). También acepta `api_key` en el cuerpo JSON. En la URL da 401 desde la base 4.5.0, aunque la cabecera sea válida |
| Métodos | GET para leer, con parámetros en la URL. POST para escribir, solo con cuerpo JSON; un formulario llega vacío |
| `success` | String `"True"` o `"False"` |
| Lectura correcta | `{success, count: int, data: [...]}` |
| Creación correcta | `{success, count: "1", data: [{insert_id}]}`; aquí `count` es string |
| Actualización correcta | `{success, count: int}`, sin `data` |
| Fallo | `{success: "False", message}`, **a menudo con HTTP 200** |
| Códigos | 400 validación · 401 key ausente, inválida o caducada · 403 permiso, módulo apagado o cliente no permitido · 405 método |
| Paginación | `limit` (50 por defecto, sin máximo; menor que 1 se toma como 1) y `offset`. No hay total |
| Límite de uso | No existe en ITFlow. Diez fallos de key por IP en 10 minutos generan una alerta |
| Caducidad | La key deja de servir al **comenzar** el día de caducidad |

Una lectura sin resultados devuelve `success: "False"` con HTTP 200. En listados equivale a lista vacía; en consulta por ID, a "no encontrado o sin acceso".

### Permisos

La key hereda el rol y los clientes permitidos de su usuario de ITFlow, que debe ser un agente activo.

| Recurso | Módulo | Lectura | Escritura |
|---|---|---|---|
| clients | Client | 1 | no se usa |
| projects, tickets, tasks, task_approvals, ticket_replies | Support, con Ticketing activo | 1 | 2 (Modify) |
| documents | Support, con IT Documentation activo | 1 | 2 (Modify) |
| credentials | Credentials | 2 (Technician: leer y crear/editar) | 2 (Modify) |

Ningún endpoint usado por el MCP requiere nivel 3 (Full).

### `client_id`

- **Lectura:** filtro opcional. `0` significa registros internos.
- **Escritura:** cliente de destino. Si se omite, vale `0`.
- En `tickets/update`, `tickets/resolve` y `documents/update` debe coincidir exactamente con el del registro.
- En proyectos, tareas, aprobaciones y `ticket_replies/create`, omitirlo o enviar `0` significa **sin filtro de cliente**, no "solo internos".
- Un usuario con lista de clientes permitidos no puede escribir con `client_id=0`, salvo que el 0 esté en su lista. Sí puede leer registros internos.

**Regla MCP:** leer primero la entidad y enviar siempre su `client_id` real.

## 2. Matriz de endpoints

Todos existen en 26.12.9. La columna 26.09.3 se conserva como referencia de versiones antiguas.

26.09.3 valida mucho menos: edita y responde tickets cerrados, acepta cualquier estado y no admite `document_markdown`. Por eso el MCP no escribirá en ella (C-15).

| Herramienta MCP | Endpoint | 26.09.3 |
|---|---|---|
| `itflow_health` | `clients/read.php?limit=1` | Sí |
| `list_clients` | `clients/read.php` | Sí |
| `list_projects`, `get_project`, `list_project_tickets`, `get_project_status` | `projects/read.php` | **No** |
| `create_project` | `projects/create.php` | **No** |
| `update_project` | `projects/update.php` | **No** |
| `apply_project_template` | `projects/apply_template.php` | **No** |
| `get_ticket` | `tickets/read.php` | Sí |
| `create_work_package` | `tickets/create.php` | Parcial: sin `ticket_project_id` |
| `update_work_package` | `tickets/update.php` | Parcial: sin `ticket_project_id` |
| `resolve_work_package` | `tickets/resolve.php` | Sí |
| `list_tasks`, `get_approval_status` | `tasks/read.php` | **No** |
| `create_task` / `update_task` / `complete_task` | `tasks/create.php`, `update.php`, `complete.php` | **No** |
| `add_internal_note`, `log_work`, `report_blocker` | `ticket_replies/create.php` | Sí |
| `request_approval` | `task_approvals/create.php` | **No** |
| `list_documents` / `create_document` / `update_document` | `documents/read.php`, `create.php`, `update.php` | Sí, con diferencias |
| `list_credentials` / `create_credential` / `update_credential` | `credentials/read.php`, `create.php`, `update.php` | No |
| `prepare_project_closure` | `projects/read.php` + `tasks/read.php` | **No** |

## 3. Endpoints

`*` = obligatorio. "Conserva" = los campos omitidos no cambian.

### Proyectos

**`projects/read.php`** — `project_id`, `client_id`, `limit`, `offset`
- Incluye proyectos completados y archivados.
- Con `project_id` añade `tickets`, `stats` y `phases`. `stats`: `tickets`, `open`, `done`, `overdue`, `tasks`, `tasks_done`, `seconds`, `billable_seconds`, `unbilled_seconds`, `last_activity`.

**`projects/create.php`** — `project_name`* (255), `client_id`, `project_description`, `project_start`, `project_due` (`AAAA-MM-DD`), `project_budget_hours`, `project_manager`, `project_contact_id`, `project_template_id`, `assign_to_manager`
- Añade `project_reference` y `tickets_raised` a la respuesta.
- Devuelve 400 si una fecha no es válida, el cierre es anterior al inicio, el manager no es un agente activo o el contacto no es del cliente. `projects/update.php` valida lo mismo.
- Notifica dentro de ITFlow al manager, sin correo.
- Con plantilla, cada ticket creado **puede enviar un SMS al contacto del proyecto** (ver `apply_template`).

**`projects/update.php`** — `project_id`* y al menos un campo de los anteriores, salvo plantilla. Conserva. Un proyecto archivado devuelve 400. Responde `count: 1` aunque nada cambie.

**`projects/apply_template.php`** — `project_id`*, `project_template_id`*, `assign_to_manager`. El proyecto debe estar abierto. Crea tickets; repetirlo los duplica.
- No envía correos, pero lanza `ticket_create` por cada ticket: **envía un SMS al contacto del proyecto** si los SMS están configurados y el contacto los aceptó.

### Tickets

**`tickets/read.php`** — `ticket_id`, `client_id`, `limit`, `offset`
- Incluye cerrados y archivados. No devuelve tareas ni respuestas.
- Los nombres de estado solo llegan al consultar por `ticket_id`.
- Devuelve `ticket_url_key`, que da acceso al ticket sin iniciar sesión: **el MCP debe eliminarlo siempre**.

**`tickets/create.php`** — `ticket_subject`*, `ticket_details`, `client_id`, `ticket_project_id`, `ticket_priority` (`Low`, `Medium`, `High`, `Urgent`), `ticket_assigned_to`, `ticket_billable` (0), `ticket_status`, `ticket_notify`, `ticket_project_phase_id`
- La respuesta añade `ticket_reference` y `ticket_url`. **`ticket_url` da acceso al ticket sin iniciar sesión: el MCP debe eliminarlo.**
- Sin `ticket_notify` no envía correos, SMS ni notificaciones, tampoco al asignado. **El MCP nunca envía este campo.**
- En tickets de cliente asigna el contacto principal si no se indica uno.
- `ticket_details` se guarda como HTML sin sanear: el MCP debe escapar el texto.
- Una prioridad inválida se convierte en `Medium` sin avisar: el MCP valida antes.
- Un `ticket_assigned_to` desconocido o inactivo se guarda como 0 (sin asignar) sin avisar, también en `update`: el MCP lo comprueba releyendo.
- Devuelve 400 con `ticket_status` 4, 5, inactivo o desconocido.
- `ticket_project_phase_id` debe ser una fase del proyecto del ticket (`tickets/ticket_model.php:117-134`); si no, devuelve 400 sin escribir. `0` significa sin fase. No hay endpoint de fases: se leen en `projects/read.php?project_id`.

**`tickets/update.php`** — `ticket_id`*, `client_id`*, y `ticket_subject`, `ticket_details`, `ticket_priority`, `ticket_assigned_to`, `ticket_project_id`, `ticket_project_phase_id`. Conserva.
- No cambia el estado. No modifica tickets cerrados.
- Reenviar `ticket_details` añade un `<br>` cada vez: enviarlo solo si cambia.
- Un contacto, activo o proveedor inválido borra el campo. El MCP no expone esos campos.
- Si ningún valor cambia puede responder `success: "False"`: el MCP comprueba releyendo.
- `ticket_project_phase_id` se valida igual que en `create`; omitido conserva la fase, `0` la quita.

**`tickets/resolve.php`** — `ticket_id`*, `client_id`*
- **ITFlow no comprueba tareas abiertas ni aprobaciones pendientes.** Esa comprobación es del MCP.
- No envía correo, pero lanza `ticket_resolve`, que envía un SMS al contacto si los SMS están configurados y los aceptó.
- Puede actuar sobre un ticket cerrado que nunca se resolvió: el MCP lo comprueba antes.

### Tareas

**`tasks/read.php`** — `ticket_id` o `task_id`*. Sin paginación. Incluye `approvals` con `approval_status`: `pending`, `approved` o `declined`.

**`tasks/create.php`** — `ticket_id`*, `task_name`* (255), `task_completion_estimate` (minutos). El ticket no puede estar resuelto ni cerrado. Asigna el último lugar en el orden.

**`tasks/update.php`** — `task_id`* y al menos uno de `task_name`, `task_order`, `task_completion_estimate`. Conserva. Se rechaza si el ticket está resuelto o cerrado.

**`tasks/complete.php`** — `task_id`*, `completed`
- ITFlow rechaza con 400 si hay aprobaciones pendientes o rechazadas.
- Crea una nota interna automática, sin tiempo. No envía correos.
- Permite completar en un ticket resuelto; solo lo impide si está cerrado.
- El MCP omite `completed`: el string `"false"` se interpretaría como completada.

### Aprobaciones

**`task_approvals/create.php`** — `task_id`*, `approval_scope`* (`internal`, `client`), `approval_type`, `approval_required_user_id`
- Se rechaza si la tarea ya está completada, o si el ticket está resuelto o cerrado.
- Con `client` **envía un correo al cliente** con un enlace de aprobación.
- Con `internal` + `specific` avisa al agente indicado dentro de ITFlow y por correo, con un enlace que **aprueba sin iniciar sesión**. Quien tenga ese correo puede aprobar.
- Si el agente indicado es el usuario de la propia key, no avisa a nadie.

**`task_approvals/approve.php`** — **prohibido en el MCP.** La API permitiría que la misma key solicite y apruebe un gate `specific` dirigido a su propio usuario.

### Notas y horas

**`ticket_replies/create.php`** — `ticket_id`*, `client_id`*, `ticket_reply`*, `ticket_reply_type`, `ticket_reply_time_worked` (`HH:MM:SS`), `ticket_status`
- Solo es pública si el tipo dice `Public`. El MCP envía siempre `Internal` fijo.
- Un tiempo mal escrito se guarda como `00:00:00` sin avisar: el MCP valida antes.
- No existe marca de facturable por nota; depende del ticket.
- Un ticket cerrado devuelve 400. También un `ticket_status` Nuevo, Cerrado o inactivo, y el 4 si quedan tareas abiertas.
- Sin `ticket_status`, una nota interna no envía correos ni SMS.
- **Con `ticket_status`, una nota interna puede escribir al cliente:** por correo, si el estado avisa en la primera respuesta, el ticket aún no la tiene y los avisos a clientes están activos; o por SMS, si el estado es 4 (Resuelto). El MCP nunca envía 4 por esta vía.

**`ticket_replies/read.php`** — `ticket_id`, `ticket_reply_id`, `type`, `client_id`, `limit`, `offset`. Se usa para verificar y conciliar notas.

**`ticket_replies/update.php`** — no se usa: podría convertir una nota interna en pública.

### Documentos

**`documents/read.php`** — `document_id`, `client_id`, `limit`, `offset`. Excluye archivados.

**`documents/create.php`** — `document_name`* (200), `document_markdown`* o `document_content` (HTML), `document_description`, `client_id`
- Markdown requiere base de datos 4.2.3 o posterior.
- **Los documentos de un cliente creados por API quedan visibles en su portal** para contactos técnicos y principales. La API no permite cambiarlo.
- Con `client_id=0` nunca aparecen en un portal.
- No se pueden vincular a un ticket o proyecto: la referencia va en una nota interna.

**`documents/update.php`** — `document_id`*, `client_id`*, campos anteriores. Conserva. Guarda la versión previa en cada llamada.

### Credenciales (fase 1.2)

`read.php`, `create.php` y `update.php` existen en `api/v1/credentials/`. El MCP no incorpora
`archive.php`, `unarchive.php` ni `delete.php`.

- `credentials/read.php` — `credential_id`, `client_id`, `limit`, `offset`. La API no ofrece una
  lectura solo de metadatos: sin `api_key_decrypt_password` no devuelve nada. La contraseña de
  descifrado va en el **cuerpo JSON del GET**, nunca en la query string; ITFlow decodifica el cuerpo
  también para GET. Si es incorrecta, responde `api_key_decrypt_password is not the one set for
  this API key` antes de leer o escribir.
- `credentials/create.php` — exige `credential_name` y `credential_password`; las escrituras
  también reciben `api_key_decrypt_password` en el cuerpo JSON porque el modelo de credenciales
  necesita cifrar los campos. `credentials/update.php` conserva los campos que se omiten.
- El máximo de texto en claro para `credential_username`, `credential_password` y
  `credential_otp_secret` es **350 bytes** por campo. ITFlow rechaza un valor mayor con
  `credential_<campo> is too long to store.`; MySQL no lo trunca.
- La clave de descifrado por API key solo desenvuelve la clave maestra **compartida del sitio**.
  Por ello, las credenciales creadas por el MCP también son visibles en la interfaz de ITFlow y
  para otras API keys.
- `read.php` devuelve en claro `credential_username`, `credential_password` y
  `credential_otp_secret`. El MCP descarta los dos últimos en el servidor; no son campos de la
  entidad de salida. El nombre de usuario sí se devuelve. La OTP se representa solo como
  `has_otp`.

## 4. Reglas obligatorias para el MCP

| ID | Regla |
|---|---|
| C-01 | Leer la entidad antes de escribir, comprobar cliente y proyecto, y enviar su `client_id` |
| C-02 | Releer después de escribir; `count` no demuestra el cambio |
| C-03 | Nunca reintentar un POST; en caso de duda, `unknown` |
| C-04 | Validar longitudes, fechas, prioridad y duración: ITFlow corrige o recorta sin avisar |
| C-05 | Notas siempre `Internal`; nunca enviar `ticket_notify` |
| C-06 | `request_approval` solo con `internal` + `specific` y un aprobador fijado en la configuración |
| C-07 | La key pertenece al usuario del owner (D-13), que también aprueba. El gate se pide como `specific` a ese usuario, se aprueba **solo en la UI** y el código no contiene ninguna ruta a `approve.php`. ITFlow no avisa de estos gates: el MCP devuelve el enlace o la referencia al agente |
| C-08 | `resolve_work_package` comprueba antes todas las tareas y aprobaciones |
| C-09 | Cambiar de estado solo a IDs incluidos en la configuración; por defecto, no se cambia |
| C-10 | `create_document` solo con `client_id=0` en v0.1, hasta poder controlar la visibilidad |
| C-11 | Filtrar **todas** las respuestas, también las de creación, con una lista de campos permitidos. Nunca devolver `ticket_url_key` ni `ticket_url` |
| C-12 | Limitar `limit` a 100 y escapar HTML en los textos enviados |
| C-13 | La API no lista los estados de ticket: sus IDs se fijan en la configuración |
| C-14 | `apply_project_template` y `resolve_work_package` se rechazan en v0.1 si el proyecto o ticket tiene contacto, porque podrían enviarle un SMS |
| C-15 | Al arrancar, comprobar que existen los endpoints de 26.12 y desactivar lo que falte. No escribir contra versiones anteriores |
| C-16 | Cambiar el estado junto a una nota puede enviar un correo al contacto, a las personas en copia (`ticket_ccs`) y a compañeros del cliente (`ticketStatusMovedByAgent` → `ticketMailSend`). Solo se cambia en tickets internos (`client_id=0`), sin contacto y con `ticket_ccs` presente y vacío |

## 5. Pendiente de verificar en vivo

- Escritura de tickets, tareas y documentos con `client_id=0`.
- Nombres e IDs de los estados de ticket del owner, y cuáles avisan al cliente.
- Si los SMS a clientes están configurados.
- Acciones propias en `functions/custom/custom_action_handler.php`.
- Comportamiento de Cloudflare ante llamadas automáticas sostenidas.

## 6. Comprobaciones hechas en la instancia real

2026-12-10, solo GET, sobre ITFlow 26.12.9 y con la key en `X-API-Key`: `clients`, `projects`, `tickets`, `tasks`, `ticket_replies`, `documents` y `technicians` responden 200; con `client_id=0` también. No hay proyectos ni tickets todavía.

Antes de actualizar, sobre 26.09.3:

| Llamada | Resultado |
|---|---|
| `clients/read.php` sin key | 401 |
| `clients/read.php` con `X-API-Key` | 401: esta versión aún no admite la cabecera |
| `clients/read.php` con key en cuerpo JSON | 200, lectura correcta |
| `tickets`, `ticket_replies` y `documents` (`read.php`) | 200, sin registros |
| `projects/read.php`, `tasks/read.php` | 404: no existen |

El servidor responde a través de Cloudflare.
