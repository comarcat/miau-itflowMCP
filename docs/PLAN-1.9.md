# Plan 1.9 — Mesa de servicio y conocimiento

Versión del roadmap de producto 2.0, sección 1.9. Ticket MST-20.
Fecha del inventario: **2026-12-14**. Autor: arquitecto.

**Nada de lo que esta versión habilita se habilita sin el owner.** La capacidad central de 1.9 es
responder públicamente a un cliente, y eso es la primera escritura de este servidor que sale hacia
un tercero y no se puede deshacer. El inventario y los criterios se escriben ahora; el interruptor
no se toca.

---

## 1. Inventario medido

Medido contra el código de ITFlow en `flow.miautrix.tech` y contra este repositorio el 2026-12-14.
No deducido del roadmap: `api/v1` se listó entero y cada grupo se abrió.

### 1a. Lo que ya está construido

| Entregable de 1.9 | Dónde está hoy | Estado |
|---|---|---|
| Ciclo de vida del ticket | `get_ticket`, `create_work_package`, `update_work_package`, `resolve_work_package` | **Hecho** |
| Notas internas | `add_internal_note` | **Hecho** |
| Asignaciones | `update_work_package` con `assigned_to` | **Hecho** |
| Información de cliente | `list_clients` | **Hecho**, al nivel de metadatos |
| Documentos de conocimiento | `list_documents`, `create_document`, `update_document` | **Hecho** para documentos de cliente |
| Registro de tiempo | `log_work` | **Hecho** |
| Políticas de aprobación | `request_approval`, `get_approval_status`, `task_approvals/create.php` | **Hecho** para tareas |
| Separar contenido del cliente de instrucciones al agente | Advertencia de dato no fiable en cada herramienta de lectura, 30 pruebas de `assert_no_customer_contact` | **Hecho**, y es la base sobre la que se apoya todo lo de abajo |
| Prioridad del ticket | `Low`, `Medium`, `High`, `Urgent` en `update_work_package` | **Hecho** |

### 1b. Lo que ITFlow sí publica y este servidor no usa

Cada uno existe en `api/v1` y **no está** en `ReadEndpoint` ni en `WriteEndpoint`.

| Entregable | Endpoints de ITFlow | Nota |
|---|---|---|
| Contactos | `contacts/` con read, create, update, archive, unarchive, delete | Es el destinatario de una respuesta pública: sin esto, el agente no sabe a quién escribe |
| Activos | `assets/` completo, más `asset_interfaces/`, `asset_notes/` | Un ticket de soporte casi siempre habla de un activo |
| Software | `software/` completo, más `software_keys/`, `seats.php`, `renew.php` | |
| Base de conocimiento | `kb_articles/` con read, create, update, archive, unarchive, delete | **Distinto de `documents/`**: los documentos son del cliente, los artículos son conocimiento propio |
| Clasificación | `categories/read.php`, de solo lectura por diseño de ITFlow, con `kind=Ticket` y `kind=kb` | Las categorías se crean en Admin > Lists; aquí solo se leen, y eso basta para clasificar |
| Personas en copia | `ticket_ccs/` | Importa para una respuesta pública: define cuántos correos salen |
| Etiquetas | `tags/` | |
| Respuestas públicas (lectura) | `ticket_replies/read.php` | Ya está en `ReadEndpoint`; `get_ticket` **descarta** lo que no es interno (`tools/tickets.py:443`) |
| Respuestas públicas (envío) | `ticket_replies/create.php` con `ticket_reply_type=Public` | Ya está en `WriteEndpoint`; el servidor fuerza `"Internal"` en nueve sitios |
| Cerrar y reabrir un ticket | `tickets/close.php`, `tickets/reopen.php` | Fuera por D-62: cerrar es del owner. Igual que en proyectos |

### 1c. Lo que ITFlow no publica

| Entregable | Medición | Consecuencia |
|---|---|---|
| **Visibilidad de SLA** | No hay endpoint de SLA en `api/v1`. La tabla `sla_assignments` existe y la usan `admin/sla.php` y `functions/sla.php`, y `tickets/ticket_model.php:36` depende de que la prioridad sea una de las cuatro cadenas exactas porque **el SLA se indexa por ellas** | Es el mismo caso que las fases: el dato existe y la API no lo expone. Entra en `docs/MANUAL-STEPS.md`, no en una tabla paralela |
| **Límites de ritmo por ticket o cliente** | No existe en ITFlow, ni podría: es una política de **este** servidor | Hay que construirla aquí, con su propio almacenamiento y su propia auditoría |
| **Firma de divulgación del agente** | No existe. Hoy lo más cercano es el `MCP-REF` que el servidor añade al detalle | Hay que decidir el texto y dónde va. En una respuesta pública **no es decorativo**: es lo que le dice al cliente que habló con una máquina |

### 1d. Lo que está decidido y sin construir

`docs/PUBLIC-REPLIES-DESIGN.md`, del 2026-12-12, ya recoge las decisiones del owner: el agente
envía **de forma autónoma**, sin liberación humana; puede leer las respuestas públicas con una
bandera explícita; y va después de las credenciales. El documento mide también lo que pasa al
enviar: `ticket_replies/create.php` llama a `ticketMailReply(...)`, el mismo camino que un agente
humano desde la interfaz, y fija `ticket_first_response_at` si estaba vacío, **moviendo métricas de
SLA**. El SMTP está configurado y operativo.

Ese diseño se escribió para 1.4 y no se implementó. 1.9 es donde el roadmap lo coloca.

---

## 2. Lo que había que preguntarle al owner — **respondido el 2026-12-14**

Estas no eran preguntas de cortesía: cada una cambiaba qué se construye. Las respuestas están en
`docs/PROJECT_MANAGEMENT.md` como D-72 a D-76. Resumen:

| # | Respuesta | Decisión |
|---|---|---|
| 1 | **Cualquier ticket dentro de su alcance de cliente**, no solo los que abrió el MCP | D-72 |
| 2 | **Envío autónomo confirmado**, sin liberación humana | D-73 |
| 3 | Firma con **solo el nombre de la empresa**, sin mencionar al asistente | D-74, con objeción del arquitecto registrada y no aceptada |
| 4 | Sin respuesta del owner: el arquitecto fija **una por ticket cada 10 min y 20 por cliente al día**, configurables | D-76 |
| 5 | Artículos de conocimiento: **lectura y escritura** | D-75, con objeción del arquitecto registrada y no aceptada |

Las dos objeciones registradas no son reservas pendientes: el owner decidió con el riesgo delante y
se construye lo que pidió. Quedan escritas porque el proyecto registra lo que se le dijo, no solo
lo que se hizo.

### Las preguntas, como se formularon

1. **¿Responde el agente a tickets que no abrió él?** El roadmap lo marca explícitamente como
   decisión previa a habilitar nada. Un agente que solo responde a lo que abrió es casi inútil en
   una mesa de servicio; uno que responde a cualquier ticket de su cliente puede contestar a algo
   que no entiende.
2. **¿Sigue en pie el envío autónomo sin liberación humana?** Es lo que el owner decidió el
   2026-12-12 para 1.4. Han pasado cinco versiones y ahora existe la caducidad de tokens, los
   permisos por herramienta y la auditoría por agente, que es justo el aparato que hacía falta para
   sostener esa decisión. Pregunto para confirmarla, no para reabrirla.
3. **¿Qué dice la firma de divulgación, y va en cada respuesta?** Propuesta: una línea fija al
   final, con el nombre de la empresa y la indicación de que la redactó un asistente supervisado.
4. **¿Qué límite de ritmo?** Propuesta: como máximo una respuesta pública por ticket cada N
   minutos y un tope diario por cliente, ambos configurables en el panel, con el rechazo auditado.
5. **¿Artículos de base de conocimiento: solo lectura o también escritura?** Leerlos es
   inofensivo. Escribirlos convierte al agente en autor de la documentación de la empresa.

---

## 3. Criterios de aceptación propuestos (K01–K12)

| ID | Criterio | Cómo se prueba |
|---|---|---|
| K01 | Una respuesta pública **nunca** se envía sin que la identidad tenga el permiso explícito | El permiso por herramienta de 1.7 es el mecanismo; sin él, la herramienta no se publica |
| K02 | El agente no puede responder fuera de su alcance de cliente | Mismo caso oculto-frente-a-inexistente que el resto |
| K03 | Un bucle de respuestas es imposible | Límite de ritmo por ticket, y una respuesta propia no dispara otra |
| K04 | La firma de divulgación va en **toda** respuesta pública y no se puede quitar desde el argumento | El servidor la añade, igual que el `MCP-REF` |
| K05 | Rechazar por límite de ritmo queda auditado con el motivo | Fila de auditoría con `denied` y causa |
| K06 | Leer una respuesta pública exige una bandera explícita | Decisión del owner del 2026-12-12 |
| K07 | El texto del cliente sigue siendo dato no fiable, y se dice en cada lectura nueva | Misma advertencia; es la defensa contra inyección, que aquí pasa a tener consecuencia externa |
| K08 | Contactos, activos, software y artículos se leen con el mismo filtro de cliente | Pruebas por nivel, como en el WBS |
| K09 | Cerrar y reabrir un ticket **no** se exponen | El contrato de rutas prohibidas los nombra |
| K10 | El panel gestiona las políticas: permiso de respuesta pública, límite y firma | Pruebas de panel y de DOM falso |
| K11 | Ninguna lectura nueva devuelve contenido de negocio al panel | D-41 |
| K12 | Una operación de envío con resultado desconocido **no se reintenta** | Es la regla de siempre, y aquí es la que evita un correo duplicado |

---

## 3a. Paso 1, hecho: contactos, activos y software (K08, parte de K07)

Tres lecturas, ninguna escritura, y ningún endpoint de escritura declarado para las tres —hay una
prueba que lo comprueba, porque «de momento no escribe» no es lo mismo que «no puede escribir».

**Lo que no vuelve es lo importante.** Los `read.php` de ITFlow son `SELECT *`, y entre las columnas
que devuelven hay tres clases de secreto:

| Columna | Qué es | Dónde queda |
|---|---|---|
| `software_key` | La clave de licencia | **Fuera**. Es un secreto guardado junto a datos que no lo son |
| `contact_pin` | El PIN del portal del contacto | **Fuera**. Es una credencial |
| `*_notes` (contacto, activo, software) | Texto libre del operador | **Fuera**. Es donde alguien apunta una contraseña |

La defensa no es un filtro: `entities.py` declara la lista de campos de cada entidad, así que una
columna que no está declarada no puede salir aunque ITFlow la mande. Las pruebas siembran las tres
a propósito y comprueban que no vuelven; una prueba que solo mirase los campos buenos pasaría
igual sobre un modelo que dejara pasar la fila entera.

| | |
|---|---|
| Herramientas | `list_contacts`, `list_assets`, `list_software`, `list_kb_articles`, `list_categories` |
| Rol | Lector, como toda lectura: no hay entrada en `MUTATION_MIN_ROLE` |
| Alcance | Por fila y por cliente. El filtro lo hace el runner, nunca la herramienta, para que una herramienta no pueda olvidarse |
| Oculto frente a inexistente | Una fila fuera de alcance responde exactamente igual que una que no existe |
| Archivadas | Ocultas salvo que se pidan con `include_archived` |
| Tope | 500 filas por listado; pasarse **falla**, no devuelve una lista corta que parece completa |

**Lo que esto destapó.** `_PRIMARY_KEYS` en `client.py` dice por qué columna pagina cada endpoint, y
los tres nuevos no estaban. El `KeyError` caía dentro de un `except Exception` genérico y el
llamante recibía «The read could not be completed.», que no nombra nada (ERR-067). Ahora hay un
contrato que exige una entrada por cada miembro de `ReadEndpoint`, así que el próximo endpoint
falla en una prueba que lo nombra.

### Conocimiento y clasificación, la parte que exigía decidir algo

Un artículo de conocimiento **no pertenece a un cliente**: se comparte con todos, con algunos o con
ninguno. Una categoría no pertenece a ninguno. Eso obligaba a decidir, no solo a programar.

**Artículos.** `list_kb_articles` recibe el cliente para el que se lee el conocimiento y acota la
fila a ese cliente. ITFlow filtra con ese mismo valor: dado un cliente devuelve solo sus artículos
publicados, visibles para clientes o públicos, y **nunca los de solo agentes**
(`functions/kb.php:98`). Sin cliente, lo que vuelve es conocimiento interno, y se acota al cliente
`0`, que es como este proyecto modela lo interno desde `create_document`. Una identidad sin alcance
sobre el `0` no ve conocimiento interno. El texto completo solo vuelve con `kb_article_id`, igual
que en los documentos, y `kb_article_public_url` **no vuelve nunca**: es un enlace de cara al
cliente.

**Categorías.** `list_categories` es la **segunda y última** lectura sin alcance, junto a
`itflow_health`. El runner ya no nombra a `itflow_health` en un `if`: lee `models.UNSCOPED_READS`,
que es una lista cerrada con su criterio escrito —no hay dato de ningún cliente involucrado, no es
que el alcance resulte incómodo de calcular—. Y por eso la entidad **descarta** `category_used` y
`category_used_by`: un recuento de cuántos registros tienen una categoría es un recuento de los
registros de un cliente, y esta es la única lectura sin alcance que lo filtre.

Son **37 herramientas** desde aquí, 19 de escritura.

---

## 4. Orden propuesto

1. Lecturas sin riesgo primero: contactos, activos, software, artículos de conocimiento y
   categorías. Amplían lo que el agente entiende sin que pueda hacer daño.
2. El aparato de política: permiso por identidad, límite de ritmo, firma, todo en el panel y
   auditado. **Antes** de que exista la herramienta que lo usa.
3. La respuesta pública, detrás de ese aparato y del permiso explícito.
4. Visibilidad de SLA documentada como paso manual, con la prioridad como única palanca real.

Los pasos 1, 2 y 4 no necesitan ninguna decisión nueva del owner. El paso 3 no empieza hasta que
estén respondidas las cinco preguntas de la sección 2.
