# Pruebas de aceptación UAT

Este plan sigue la decisión D-08 en orden: simulación, solo lectura en producción, backup de ITFlow, escrituras limitadas al proyecto piloto y lectura de progreso/cierre. Los casos no están aprobados hasta que exista evidencia. No incluir claves, tokens, datos de otros clientes ni cuerpos completos de ITFlow. A11 y errores 5xx/timeout de A13 se ejecutan únicamente con el fake.

La columna “Criterio de aceptación” conserva el texto de la sección 9 de `Miautrix-ITFlow-MCP-Project-v0.1.md`. Las filas LAN verifican la configuración de despliegue y no amplían esos criterios. Toda escritura identifica quién la ejecuta y cómo se concilia o deshace; el MCP no borra ni cierra entidades.

## Etapa 1 — Simulación

Use el fake ITFlow, una base temporal y secretos ficticios. La simulación no cuenta como aceptación de lecturas o escrituras reales.

| ID | Precondiciones y pasos | Criterio de aceptación | Evidencia | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|---|
| A10 | Repetir el mismo `operation_id` y luego usar payload distinto con ese ID. | misma operación no duplica; payload distinto rechazado | Prueba y estado del fake. | QA | Descartar fake y SQLite temporales. |  |
| A11 | Simular timeout antes y después de aplicar un POST; consultar el estado. | estado unknown y sin repetición automática | Prueba y auditoría fake. | QA | Descartar fake y SQLite temporales. |  |
| A12 | Crear dos identidades de scopes separados; probar acceso cruzado y endpoints prohibidos. | acceso cruzado y endpoints prohibidos rechazados | Prueba y lista de herramientas. | QA | Descartar fake y SQLite temporales. |  |
| A13 | Probar `success: False` en HTTP 200, 403, 429, timeout, 5xx, JSON inválido y datos inválidos. | 200 con success False, 403, 429, timeout y datos inválidos tratados | Resultados del fake; 5xx y timeout marcados fake-only. | QA | Descartar fake y SQLite temporales. |  |
| A15 | Respaldar SQLite temporal, reiniciar el proceso y recuperar estado. | servicio recupera auditoría y operaciones pendientes | Logs redactados y estado temporal. | QA | Descartar fake y SQLite temporales. |  |
| A17 | Enviar dos llamadas simultáneas con el mismo ID. | dos llamadas con mismo operation_id no generan duplicados | Conteo de escrituras fake. | QA | Descartar fake y SQLite temporales. |  |

## Etapa 2 — Solo lectura en producción

Entrada: `MCP_READ_ONLY=true`, key válida, allowlists revisadas, ITFlow 26.12.9 confirmado y roles aprobados. No ejecutar mutaciones.

| ID / comprobación | Precondiciones y pasos | Criterio de aceptación | Evidencia | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|---|
| A01 | Conectar un cliente aprobado, descubrir herramientas y ejecutar lecturas autorizadas. | tools/list y lectura real funcionan; secretos ausentes | Salida redactada, versión y log. | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| A12 | Probar lectura autorizada y acceso cruzado con identidades de producción de solo lectura. | acceso cruzado y endpoints prohibidos rechazados | Resultados de lectura y herramientas disponibles. | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| LAN-1 | Desde un computador permitido, descargar `origin_ca_rsa_root.pem` de Cloudflare y confiarlo solo en el proceso MCP cliente; consultar `https://mcp-flow.miautrix.tech:8765/healthz` y `/mcp`. | TLS válido con la raíz Origin y acceso del origen autorizado | Salida redactada de curl/cliente. | Operador y owner | Retirar la variable del proceso y borrar el bundle temporal. |  |
| LAN-2 | Desde el computador permitido, enviar una solicitud a `/mcp` sin bearer token. | Respuesta HTTP 401 | Código HTTP y origen de prueba. | Operador y owner | Retirar la variable del proceso y borrar el bundle temporal. |  |
| LAN-3 | Desde un computador cuya IP no esté en `MCP_ALLOWED_SOURCES`, enviar una solicitud a `/mcp` con un bearer token válido. | Respuesta HTTP 403 por origen no permitido incluso con token válido | Código HTTP y origen de prueba. | Operador y owner | Retirar la variable del proceso y borrar el bundle temporal. |  |
| LAN-4 | En el LXC, ejecutar `sudo ss -lntp` y revisar el puerto 8765. | Listener en IP explícita o loopback; no `0.0.0.0:8765` ni `[::]:8765` | Salida redactada de `ss`. | Operador y owner | No se modifica ITFlow. |  |

## Etapa 3 — Backup de ITFlow

Este checklist es independiente del backup SQLite del MCP y se completa antes de permitir escrituras. El procedimiento y restauración son los del owner para ITFlow.

| Comprobación | Evidencia requerida | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|
| Backup ITFlow terminado | Fecha, alcance y ubicación protegida. | Owner | Aplicar retención del backup ITFlow. |  |
| Backup ITFlow verificado y restaurable | Resultado de verificación o ensayo aprobado. | Owner | Seguir el procedimiento de restauración ITFlow. |  |
| Backup ITFlow distinguible del backup SQLite MCP | Identificadores y ubicaciones separados. | Owner | Conservar ambos según retención aprobada. |  |
| Instalación de prueba y rollback MCP aprobados | Evidencia de rollback y revisión de datos de auditoría. | Owner | Restaurar snapshot de prueba. |  |
| Gate G5 | Owner registra autorización explícita de escritura únicamente en el proyecto piloto. | Owner | Revocar autorización y mantener `MCP_READ_ONLY=true`. |  |

No continúe si falta una fila o si el owner no autoriza G5.

## Etapa 4 — Escrituras en el proyecto piloto

Después del backup y G5, el owner limita las identidades a un proyecto interno sin contactos, abre una ventana autorizada y permite escrituras. No tocar otros proyectos o clientes. Verifique las escrituras en ITFlow y concilie manualmente cualquier resultado incierto.

| ID | Precondiciones y pasos | Criterio de aceptación | Evidencia | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|---|
| A02 | Crear proyecto interno piloto y revisar en UI. | proyecto visible en UI, scope y fechas correctos | ID, captura UI y auditoría redactada. | Owner y operador | Conciliar manualmente en ITFlow; MCP no borra. Restaurar ITFlow solo según decisión del owner. |  |
| A03 | Con proyecto A02 aprobado, crear dos tickets vinculados y tareas ordenadas. | dos tickets vinculados y tareas ordenadas visibles | IDs y capturas UI. | Owner y operador | Conciliar manualmente en ITFlow; MCP no borra. Restaurar ITFlow solo según decisión del owner. |  |
| A04 | Actualizar un campo permitido y releer; controlar una modificación concurrente. | cambios permitidos verificados por lectura | Valores antes/después y lectura de verificación. | Owner y operador | Corregir manualmente el campo en ITFlow con el owner. |  |
| A05 | Añadir nota interna y registrar duración en ticket piloto sin contacto. | nota interna, duración correcta, sin correo público | Captura UI, auditoría redactada y verificación de correo. | Owner y operador | Conciliar manualmente en ITFlow; la nota no se elimina por MCP. |  |
| A06 | Reportar bloqueo de ticket piloto y revisar nota/estado. | causa y acción registrada, estado según mapeo | ID y captura UI. | Owner y operador | Conciliar manualmente en ITFlow con el owner. |  |
| A07 | Solicitar gate de tarea piloto; comprobar bloqueo pendiente; aprobar en UI humana y volver a leer. | pendiente impide completar; aprobación humana habilita | Estado UI y salida MCP. | Owner aprobador y operador | El owner conserva o corrige la aprobación desde ITFlow; no aprobar por MCP. |  |
| A08 | Crear y actualizar documento interno vinculado al ticket piloto. | documento interno y referencia al ticket; versión previa conservada | Captura e historial de versiones UI. | Owner y operador | Conciliar manualmente en ITFlow; no eliminar versiones por MCP. |  |
| A16 | En Claude Code y Codex, probar lectura y una escritura permitida por rol; probar una escritura prohibida por rol. Hermes queda fuera del alcance de v0.1 según D-24; no ejecutar pasos de Hermes. | Claude Code y Codex prueban lectura/escritura según rol. Hermes: fuera del alcance de v0.1 según D-24. | Cliente, rol, resultados y auditoría redactada. | Owner y operador | Conciliar manualmente en ITFlow; MCP no borra. |  |
| A18 | Tras A05/A08, revisar notas, documentos, alcance y eventos potenciales; no usar contactos. | sin divulgación pública ni exposición cruzada; efectos documentados | Eventos y auditoría redactada. | Owner y operador | No divulgar; corregir manualmente efectos con el owner. |  |

Al terminar la ventana, restaure `MCP_READ_ONLY=true` y confirme estado del servicio. No interprete éxito de un POST como aprobación humana ni como cierre.

## Etapa 5 — Lectura de progreso y cierre humano

A09 depende de los datos creados por A02 y A03; ejecute solo después de que existan proyecto, tickets y tareas. El cierre real continúa siendo una acción humana en ITFlow.

| ID | Precondiciones y pasos | Criterio de aceptación | Evidencia | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|---|
| A09 | Con A02 y A03 completos, consultar progreso y comparar con UI. | coincide con UI, distingue tareas y tickets | Salida y captura UI. | Owner y operador | No se modifica ITFlow. |  |
| A14 | Probar primero en fake trabajo pendiente; en piloto comprobar impedimentos y visibilidad del cierre humano. | trabajo pendiente bloquea preparación; cierre humano visible | Lista de impedimentos y captura UI. | Owner y operador | No se modifica ITFlow; el owner decide cualquier cierre desde UI. |  |

## Gate G6

El owner decide G6 después de UAT: aceptación de UAT y autorización de producción. Registre la decisión y fecha. G6 no amplía scopes, no autoriza aprobación por MCP y no elimina la revisión humana de cierre.
