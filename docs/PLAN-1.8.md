# Plan 1.8 — Project Management & WBS

**Estado:** inventario hecho, implementación empezada. Escrito el 2026-12-14.
**Entrada del roadmap:** `docs/ROADMAP-2.0.md`, sección 4, versión 1.8.
**Regla que se aplica primero (RG02 y sección 6 del roadmap):** inventariar lo existente antes de
escribir una línea.

---

## 1. Lo que pide 1.8, desglosado

El roadmap pide, literalmente: ciclo de vida nativo de proyecto; listar, detallar, **crear,
actualizar y reordenar fases donde la API oficial lo soporte**; asociación y reasignación de
tickets; tareas, asignaciones, tiempos, progreso, aprobaciones, documentación, plantillas y cierre;
una herramienta de **contexto consolidado de proyecto y WBS** con pertenencia validada de
proyecto/fase/ticket; **no** añadir una base de fases paralela ni un editor de proyectos; y una
pantalla que muestre **permisos administrativos y diagnóstico de capacidades de la API**, no
contenido de negocio de ITFlow.

El modelo WBS que fija: Proyecto → Fase (nivel 1) → Ticket / paquete de trabajo (nivel 2) →
Tarea de ticket (nivel 3).

---

## 2. Inventario medido, no supuesto

### Lo que ya existe y cubre parte de 1.8

| Entregable de 1.8 | Herramienta que ya lo hace | Estado |
|---|---|---|
| Ciclo de vida de proyecto | `create_project`, `update_project`, `get_project`, `list_projects` | **Cubierto** |
| Progreso de proyecto | `get_project_status` | **Cubierto** |
| Listar fases | `get_project` devuelve `phases` | **Cubierto** |
| Asociar y reasignar tickets a fase | `create_work_package` y `update_work_package` con `phase_id` | **Cubierto**, validado por ITFlow |
| Tickets de un proyecto | `list_project_tickets` | **Cubierto** |
| Tareas y asignaciones | `create_task`, `update_task`, `list_tasks` | **Cubierto** |
| Tiempos | `log_work` | **Cubierto** |
| Aprobaciones | `request_approval`, `get_approval_status`, `complete_task` | **Cubierto** |
| Documentación | `create_document`, `update_document`, `list_documents` | **Cubierto** |
| Plantillas | `apply_project_template` | **Cubierto** |
| Cierre | `prepare_project_closure`, `resolve_work_package` | **Cubierto** |

**Nueve de los doce entregables ya están construidos.** 1.8 no es una versión de funcionalidad
nueva masiva: es una versión de *estructura* sobre lo que ya hay.

### Lo que falta

| # | Falta | Por qué importa |
|---|---|---|
| W01 | **Herramienta de contexto consolidado / WBS** | Hoy un agente necesita de 3 a 1+N llamadas para ver un proyecto entero: `get_project`, `list_project_tickets` y un `list_tasks` por ticket. Es el único entregable realmente ausente |
| W02 | **Pertenencia validada entre niveles** | Nada comprueba hoy que un ticket pertenezca a la fase que dice, ni que una tarea pertenezca al ticket pedido, más allá de lo que valide ITFlow en escritura |
| W03 | **Diagnóstico de capacidades de la API en el panel** | `itflow_health` lo sabe por MCP, pero el panel no lo muestra, y el roadmap lo pide ahí |
| W04 | **Permisos administrativos visibles en el panel** | Con el I07 de 1.7 ya hay listas por herramienta, pero nadie ve el **conjunto efectivo** de una identidad |
| W05 | **Pasos manuales documentados para los huecos de la API** | El roadmap lo exige en el criterio de salida, no como cortesía |
| W06 | **Ciclo de vida de proyecto: completar, reabrir, archivar** | ITFlow lo soporta y el MCP no lo expone. Requiere decisión del owner por chocar con la D-62 |

### El hueco de la API, medido

**Crear, actualizar y reordenar fases no se puede hacer: ITFlow no expone endpoint de fases.** Lo
medido, con cita: las fases se leen dentro de `projects/read.php?project_id` (campo `phases`), y
`ticket_project_phase_id` se valida contra las fases del proyecto del ticket en
`tickets/ticket_model.php:117-134`; si no cuadra, devuelve 400 sin escribir. No hay
`project_phases/create.php` ni equivalente. Está en `docs/API-CONTRACT.md:111` desde 1.1.1, y fue
causa de la ERR-055.

**Corroborado contra el código fuente de ITFlow el 2026-12-14**, no solo contra nuestra medición:
en todo `api/v1` no hay ni un fichero cuyo nombre contenga `phase`, `milestone`, `stage` o `wbs`.
El directorio `projects/` contiene exactamente: `apply_template.php`, `archive.php`, `complete.php`,
`create.php`, `delete.php`, `project_model.php`, `read.php`, `reopen.php`, `unarchive.php`,
`update.php`.

### Lo que esa lectura descubrió, y no estaba inventariado

**ITFlow expone cinco operaciones de ciclo de vida de proyecto que el MCP no usa:** `complete`,
`reopen`, `archive`, `unarchive` y `delete`. El roadmap pide «ciclo de vida nativo de proyecto», así
que el hueco es real y hay que nombrarlo. **No las implemento esta noche, y no por falta de tiempo:**

| Operación | Por qué no se añade sin decisión del owner |
|---|---|
| `projects/complete.php` | Marcar un proyecto como completo **es cerrar**, y la D-62 dice que cierra el owner. Añadirla a un agente contradice una decisión vigente |
| `projects/reopen.php` | Reabrir es la otra mitad de lo mismo |
| `projects/archive.php` y `unarchive.php` | Archivar saca un proyecto de la vista de todo el mundo; es reversible, pero es un cambio de estado global |
| `projects/delete.php` | **No se implementa nunca.** Borrar no es reversible y ninguna versión del roadmap lo pide |

Esto es ampliación de alcance y por tanto decisión del owner. Queda en la sección 5.

El roadmap ya lo contempla —«where official API supports it»— así que **1.8 cumple ese entregable
documentando el paso manual, no inventando una tabla de fases**, que además está prohibida
explícitamente. El owner ya crea las fases en la interfaz de ITFlow; eso es el paso manual, y queda
escrito como tal.

---

## 3. Criterios de aceptación propuestos (W01–W10)

| ID | Criterio | Cómo se mide |
|---|---|---|
| W01 | Una sola llamada devuelve el árbol completo Proyecto → Fase → Ticket → Tarea | Comparación campo a campo contra las llamadas sueltas equivalentes |
| W02 | Un ticket aparece bajo la fase a la que pertenece, y nunca bajo otra | Proyecto con varias fases y tickets repartidos, incluida la fase 0 |
| W03 | Los tickets sin fase aparecen, no se pierden | `ticket_project_phase_id = 0` sale en un grupo propio |
| W04 | El alcance se aplica en **cada** nivel, no solo en la raíz | Identidad con `ticket_ids` ve el proyecto y solo sus tickets |
| W05 | Un proyecto fuera de alcance da «no encontrado», igual que hoy | Mismo código y mismo mensaje que `get_project` |
| W06 | La herramienta no escribe nunca | Registrada como lectura; `MUTATION_MIN_ROLE` no la contiene |
| W07 | El coste en llamadas está acotado y es visible | Tope de tickets y de tareas, dicho en la respuesta cuando se recorta |
| W08 | El texto de ITFlow sigue marcado como no fiable | Misma advertencia que las demás lecturas |
| W09 | El panel muestra el **conjunto efectivo de herramientas** por identidad | Coincide con `tools_for_identity` |
| W10 | El panel muestra el diagnóstico de capacidades de la API | Endpoints de lectura y su estado, sin contenido de negocio |

---

## 4a. Paso 1, hecho: `get_project_wbs` (W01–W08)

| | |
|---|---|
| Qué devuelve | Proyecto → fases → tickets de cada fase → tareas de cada ticket, en **una** llamada |
| Fuente | Las mismas de siempre: `projects/read.php?project_id` para fases y tickets, `tasks/read.php` para tareas. **Ninguna tabla nueva**, que es lo que el roadmap prohíbe |
| Sin fase | Los tickets con `ticket_project_phase_id = 0` van en un grupo propio, no se pierden |
| Alcance | Comprobado **por ticket**, no solo en la raíz; la prueba usa un ticket de otro cliente dentro del mismo proyecto, que es el caso que lo demuestra |
| Topes | 100 tickets por proyecto y 200 tareas por ticket, dichos en las advertencias cuando recortan |
| Honestidad | `complete: true|false`. Si falta algo —por permisos o por tope— lo dice en vez de insinuar que el árbol está entero |
| Incoherencias | Un ticket que nombra una fase que el proyecto ya no tiene, o una tarea que vuelve con otro ticket, salen en `inconsistencies`. **No se ocultan**: esa es justo la incidencia de datos que un operador necesita ver |
| Coste | Con `include_tasks=false`, una sola llamada a ITFlow en vez de una por ticket |

**Por qué las incoherencias se reportan y no se corrigen.** ITFlow valida la fase al escribir, así
que un ticket que nombra una fase inexistente significa que alguien borró la fase en la interfaz
después. Reordenar el árbol por nuestra cuenta sería inventar una verdad que ITFlow no tiene.

Son 30 herramientas desde esta versión, y la prueba que cuenta sigue siendo la segunda línea del
test: dos herramientas con el mismo nombre público se taparían entre ellas sin error en ninguna
parte.

## 4b. Paso 2, hecho: ciclo de vida reversible (D-67)

El owner aprobó que los agentes muevan las demás etapas del proyecto y aceptó mi objeción sobre
reabrir. Resultado: **se exponen `archive_project` y `unarchive_project`; `complete`, `reopen` y
`delete` no.**

| | |
|---|---|
| Rol mínimo | `orchestrator` las dos |
| Idempotencia | **Por estado, no por reintento**: pedir lo que ya es cierto devuelve un plan satisfecho y **no hace POST** |
| Proyecto completado | Archivarlo se rechaza con `precondition_failed`: es un estado del owner y moverlo sería pisarle la decisión |
| Guardarraíl | `test_no_forbidden_path_in_any_enum` prohibía `archive` a propósito. **Lo estreché, no lo quité**: las dos rutas van nombradas una a una, así que añadir `complete.php`, `reopen.php` o cualquier cosa con `delete` sigue rompiendo esa prueba |

Son **32 herramientas** desde esta versión, 19 de ellas de escritura.

## 4c. Pasos 3 y 4, hechos: el panel dice la verdad sobre permisos y API (W09, W10, W05)

**W09, conjunto efectivo.** Desde 1.7 el conjunto de una identidad es el del rol, cortado por una
lista de permitidas y menos una de denegadas. El panel enseñaba las tres entradas y dejaba la
aritmética al operador, que es exactamente donde se esconde un estrechamiento mal escrito: una
errata en la lista quita una herramienta y todas las columnas siguen pareciendo correctas. Ahora la
columna **Effective tools** la calcula el servidor llamando a `tools_for_identity`, la misma función
que responde la petición real, así que columna y política no pueden discrepar. La celda dice el
número y la lista completa va en el `title`.

**W10, capacidades de la API.** `POST /api/capabilities` prueba cada endpoint de lectura con la
credencial de **esa** identidad y devuelve una palabra por endpoint. Nunca una fila, ni un recuento,
ni texto de ITFlow (D-41). Es POST y no GET, como la prueba de conexión, porque sale a la red y deja
rastro en la auditoría; la comprobación CSRF solo aplica a una petición con cuerpo.

| | |
|---|---|
| Qué prueba | Los seis endpoints de lectura, con `limit=1`. Credenciales **no**, porque «denegado» sería la respuesta de cualquier servidor sin contraseña de descifrado, y eso es configuración, no fallo |
| Qué responde | `available`, `missing`, `denied`, `unavailable` o `unreachable` |
| Huecos conocidos | Tabla fija, no sondeada: sondear una capacidad que ITFlow no publica solo inventaría una respuesta |
| Auditoría | `capabilities.read`, con el nombre y cuántos endpoints respondieron. Nada más |

**W05, pasos manuales.** `docs/MANUAL-STEPS.md`: qué falta, por qué falta, qué sí puede el MCP y
qué pasos hay que dar a mano en la interfaz de ITFlow. Cubre fases, completar y reabrir, borrar,
secretos de credenciales y los límites del panel. El panel enseña la misma tabla de huecos, para
que quien encuentre la carencia la entienda en el mismo sitio donde la encuentra.

Trece pruebas nuevas en `tests/panel/test_capabilities.py`, una de ellas recorriendo **todos** los
roles para probar que la columna coincide con el resolutor en cada uno, más dos comprobaciones en
el arnés de DOM falso.

## 5. Lo que necesito del owner

1. ~~¿Pueden los agentes completar, reabrir o archivar un proyecto?~~ **Resuelto el 2026-12-14
   (D-67):** archivar y desarchivar sí, completar y reabrir no, borrar nunca.
2. ~~**Ventana para el proyecto representativo** contra el ITFlow real, que es el criterio de salida
   de 1.8.~~ **Resuelto el 2026-12-14:** el owner autorizó instalar, 1.8.0 quedó en producción como
   `release-bd5ef4a862360f48`, y `get_project_wbs` leyó el proyecto `miau-itflowMCP` entero contra
   el ITFlow real: 4 fases más el grupo sin fase, 15 tickets, 5 tareas, `complete: true`, sin
   incoherencias y sin advertencias, con y sin tareas. **1.8 queda cerrada.**
3. Sigue abierto de 1.7: quién es el **segundo administrador** del panel (paso 7).

---

## 4. Orden propuesto

1. `get_project_wbs`: el árbol consolidado con pertenencia validada (W01–W08). **Es el grueso.**
2. Panel: conjunto efectivo de herramientas por identidad (W09).
3. Panel: diagnóstico de capacidades de la API (W10).
4. Documentar los pasos manuales de los huecos de la API (W05), empezando por las fases.
5. Proyecto representativo de punta a punta contra el ITFlow real, que es el criterio de salida.

El paso 5 necesita ventana del owner, como el 7 de 1.7.
