# Pruebas de aceptación UAT

Este plan no registra casos como aprobados. El orden sigue D-08: **simulación → solo lectura en producción → backup de ITFlow → escrituras limitadas al proyecto piloto → lectura de progreso y cierre**. La etapa de backup tiene su propia lista obligatoria antes de habilitar escrituras. G5 requiere instalación de prueba, rollback probado y autorización de escritura piloto; G6 requiere UAT aceptado y autorización de producción por el owner. No se pasa un gate por inferencia. A11 y los escenarios 5xx de A13 se ejecutan solo en el fake; nunca se inducen en producción.

La evidencia se redacta antes de adjuntarla. No incluir keys, tokens, información de otros clientes ni cuerpos completos de ITFlow. Cada resultado queda en blanco hasta que exista evidencia adecuada.

## Etapa 1 — Simulación

Use el fake ITFlow, almacenamiento temporal y credenciales evidentemente ficticias. La simulación no cuenta como aprobación de lecturas ni escrituras reales.

| ID | Precondiciones | Pasos | Criterio de aceptación (sección 9) | Evidencia a adjuntar | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|
| A10 | Fake y SQLite temporal disponibles | Repetir mismo `operation_id`; después cambiar payload conservando el ID | misma operación no duplica; payload distinto rechazado | Salida de pruebas y estado fake | QA | Descartar fake y SQLite temporales. |  |
| A11 | Fake con timeout antes y después de aplicar POST | Simular ambos escenarios y consultar estado | estado unknown y sin repetición automática | Prueba y auditoría fake | QA | Descartar fake y SQLite temporales. |  |
| A12 | Dos identidades con scopes separados | Intentar acceso cruzado y recorrer endpoints permitidos | acceso cruzado y endpoints prohibidos rechazados | Pruebas y lista de endpoints | QA | Descartar fake y SQLite temporales. |  |
| A13 | Fake con fallos configurables | Probar success False HTTP 200, 403, 429, timeout, 5xx, JSON inválido y datos inválidos | 200 con success False, 403, 429, timeout y datos inválidos tratados | Resultados del fake; 5xx/timeout marcados fake-only | QA | Descartar fake y SQLite temporales. |  |
| A15 | SQLite de prueba respaldado | Reiniciar proceso simulado y recuperar estado | servicio recupera auditoría y operaciones pendientes requieren conciliación | Logs y estado SQLite temporal | QA | Descartar fake y SQLite temporales. |  |
| A17 | Fake, dos llamadas simultáneas con el mismo ID | Lanzar ambas llamadas al mismo tiempo | dos llamadas con mismo operation_id no generan duplicados | Prueba de concurrencia y conteo de escrituras fake | QA | Descartar fake y SQLite temporales. |  |

## Etapa 2 — Solo lectura en producción

Gates de entrada: build y revisión aprobados; `MCP_READ_ONLY=true`; allowlists revisadas; key válida; ITFlow 26.12.9 confirmado. No ejecutar operaciones mutantes.

Para la variante LAN con TLS, registre por separado estas comprobaciones antes de declarar A01 listo. `curl` sin autorización debe recibir 401 del endpoint MCP; la comprobación de firewall se hace desde una estación fuera del CIDR permitido. No abra el listener en interfaces comodín para probarlo.

| Comprobación LAN | Pasos | Evidencia | Quién | Cómo deshacer | Resultado |
|---|---|---|---|
| Equipo autorizado conecta por TLS | Desde una estación permitida, ejecute `curl.exe --cacert private-ca.crt https://IP_PRIVADA:8765/healthz` y conecte al endpoint `/mcp` | Resultado de TLS y herramienta health, sin token en evidencia | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| Solicitud sin bearer token es rechazada | `curl.exe --cacert private-ca.crt -i https://IP_PRIVADA:8765/mcp` | Código HTTP 401 | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| Origen fuera del CIDR no conecta al puerto | Desde una estación fuera de `MCP_ALLOWED_SOURCES`, intente `Test-NetConnection IP_PRIVADA -Port 8765` y, si conecta, solicite `/mcp` sin token | HTTP 403 por fuente no permitida; estación y resultado | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| No existe listener wildcard | En LXC, ejecute `sudo ss -lntp` y revise puerto 8765 | Listener solo en loopback o IP privada explícita; sin `0.0.0.0:8765` ni `[::]:8765` | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |

| ID | Precondiciones | Pasos | Criterio de aceptación (sección 9) | Evidencia a adjuntar | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|
| A01 | MCP instalado con key y token owner; solo lectura activa | Consultar health, descubrir herramientas y hacer lecturas autorizadas | tools/list y lectura real funcionan; secretos ausentes | Salida redactada, versión y log | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |
| A12 | Dos identidades de producción con scopes mínimos; solo lectura | Probar lectura autorizada y acceso cruzado; comprobar que endpoints prohibidos no existen | acceso cruzado y endpoints prohibidos rechazados | Resultado de lecturas y lista de herramientas | Operador y owner | No se modifica ITFlow; cerrar sesión del cliente. |  |

## Etapa 3 — Backup de ITFlow (checklist propio; requisito de G5)

El owner sigue el procedimiento de backup del propio servidor ITFlow, distinto del respaldo SQLite del MCP. Adjunte evidencia de backup completo y verificación de restaurabilidad. No habilite escrituras hasta que el owner marque la lista.

| Comprobación | Evidencia requerida | Quién | Cómo deshacer | Resultado |
|---|---|---|
| Backup de ITFlow completado mediante el procedimiento del owner | Registro de fecha, alcance y destino redactados | Owner | Seguir retención/restauración del backup ITFlow. |  |
| Backup verificado y restauración posible según el checklist de ITFlow | Resultado de verificación o ensayo aprobado por el owner | Owner | Seguir retención/restauración del backup ITFlow. |  |
| Backup separado y distinguible del backup de SQLite del MCP | Identificador de ambos respaldos y ubicación protegida | Owner | Seguir retención/restauración del backup ITFlow. |  |
| Rollback del MCP probado en instalación de prueba y datos de auditoría preservados/conservados | Evidencia del ensayo y revisión del owner | Owner | Seguir retención/restauración del backup ITFlow. |  |
| Gate G5: instalación de prueba, rollback probado y autorización explícita de escrituras en piloto | Decisión/fecha del owner | Owner | Seguir retención/restauración del backup ITFlow. |  |

## Etapa 4 — Escrituras acotadas al proyecto piloto

Solo después del checklist de backup y de G5. El owner limita scopes al piloto interno sin contactos; configura `MCP_READ_ONLY=false` y autoriza la ventana. No tocar otros proyectos o clientes.

| ID | Precondiciones | Pasos | Criterio de aceptación (sección 9) | Evidencia a adjuntar | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|
| A02 | A01 aprobada; piloto interno autorizado; backup checklist y G5 completos | Crear proyecto interno y revisar en UI | proyecto visible en UI, scope y fechas correctos | ID, captura UI y auditoría redactada | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A03 | Proyecto piloto A02 visible y aprobado | Crear dos tickets vinculados y tareas; revisar orden | dos tickets vinculados y tareas ordenadas visibles | IDs y capturas UI | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A04 | Entidad de piloto y `updated_at` conocido | Actualizar campo permitido, releer y probar conflicto concurrente controlado | cambios permitidos verificados por lectura | Valores antes/después y resultado de conflicto | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A05 | Ticket piloto interno, sin contacto | Añadir nota interna y registrar duración | nota interna, duración correcta, sin correo público | Captura, auditoría redactada y verificación de correo | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A06 | Ticket piloto sin contacto; mapeo de estado revisado | Reportar bloqueo y comprobar estado/nota | causa y acción registrada, estado según mapeo | ID y captura UI | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A07 | Tarea piloto con gate y aprobador owner | Solicitar gate; comprobar que no se completa pendiente; aprobar en UI y volver a comprobar | pendiente impide completar; aprobación humana habilita | Estados UI y salida MCP | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A08 | Proyecto interno y documento piloto | Crear y actualizar documento | documento interno y referencia al ticket; versión previa conservada | Captura UI e historial | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |
| A16 | Roles y clientes aprobados individualmente; clientes soportados disponibles | Desde Claude Code, Codex y Hermes, probar lectura y escritura permitidas para cada rol y rechazo de una escritura fuera del rol; Windmill solo si hay cliente compatible | Claude, Codex y Hermes prueban lectura/escritura según rol; Windmill solo si cliente disponible | Cliente, rol, resultados de lectura/escritura y auditoría redactada | Owner y operador | Revertir únicamente escrituras de piloto por el procedimiento manual aprobado en ITFlow; no hay borrado MCP | Owner y operador | Conciliar o revertir manualmente en ITFlow con el backup aprobado; MCP no borra. |  |

## Etapa 5 — Lectura del progreso y cierre humano

Ejecute estas comprobaciones solo después de que A02 y A03 hayan creado los registros necesarios; el cierre efectivo permanece manual en ITFlow.

| ID | Precondiciones | Pasos | Criterio de aceptación (sección 9) | Evidencia a adjuntar | Quién | Cómo deshacer | Resultado |
|---|---|---|---|---|---|
| A09 | A02 y A03 completadas; tickets y tareas del piloto existen | Consultar progreso y comparar con UI | coincide con UI, distingue tareas y tickets | Salida y captura UI | Owner y operador | No se modifica ITFlow. |  |
| A14 | Prueba equivalente en fake completada en simulación; piloto con trabajo pendiente y autorización humana | Comprobar impedimentos en el piloto; el cierre solo lo hace una persona en UI si autorizado | trabajo pendiente bloquea preparación; cierre humano visible | Lista de impedimentos y captura UI | Owner y operador | No se modifica ITFlow. |  |
| A18 | A05 y A08 completadas; no hay contactos en entidades piloto | Revisar notas, documentos, alcance y eventos potenciales | sin divulgación pública ni cruce de datos; efectos potenciales conocidos | Eventos, capturas y auditoría redactada | Owner y operador | No se modifica ITFlow. |  |

Al terminar los casos requeridos, el owner decide G6: UAT aceptado y producción autorizada. Una aceptación UAT no amplía scopes ni cambia el gate humano de aprobaciones/cierre.
