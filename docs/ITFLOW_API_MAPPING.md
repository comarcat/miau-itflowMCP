# Correspondencia entre herramientas MCP y endpoints de ITFlow

Version 1.6.0. Derivado de `src/miautrix_itflow_mcp/endpoints.py` y de los planes de operacion de
`src/miautrix_itflow_mcp/tools/`.

El servidor **no construye URLs libremente**: los endpoints son un enum cerrado. Una herramienta no
puede alcanzar un endpoint que no este en esta lista, y anadir uno exige tocar `endpoints.py`, que
es un modulo congelado y solo aditivo.

## Endpoints de lectura (7)

| Endpoint | Usado por |
|---|---|
| `clients/read.php` | `list_clients`, `get_project`, y la resolucion de cliente de credenciales |
| `projects/read.php` | `list_projects`, `get_project`, `get_project_status`, `prepare_project_closure`, y la relectura de las escrituras de proyecto |
| `tickets/read.php` | `get_ticket`, `list_project_tickets`, y la relectura de las escrituras de ticket |
| `tasks/read.php` | `list_tasks`, `get_approval_status`, `prepare_project_closure`, y la relectura de las escrituras de tarea |
| `ticket_replies/read.php` | `get_ticket`, `get_project_status`, y la verificacion de toda nota o entrada de tiempo recien escrita |
| `documents/read.php` | `list_documents`, y la relectura de las escrituras de documento |
| `credentials/read.php` | `list_credentials`, y la relectura de las escrituras de credencial **(solo si la funcion esta configurada)** |

## Endpoints de escritura (15)

| Herramienta MCP | Endpoint | Rol minimo |
|---|---|---|
| `create_project` | `projects/create.php` | `orchestrator` |
| `update_project` | `projects/update.php` | `orchestrator` |
| `apply_project_template` | `projects/apply_template.php` | `orchestrator` |
| `create_work_package` | `tickets/create.php` | `orchestrator` |
| `update_work_package` | `tickets/update.php` | `orchestrator` |
| `resolve_work_package` | `tickets/resolve.php` | `orchestrator` |
| `create_task` | `tasks/create.php` | `orchestrator` |
| `update_task` | `tasks/update.php` | `orchestrator` |
| `complete_task` | `ticket_replies/create.php` **y luego** `tasks/complete.php` | `executor` |
| `add_internal_note` | `ticket_replies/create.php` | `executor` |
| `log_work` | `ticket_replies/create.php` | `executor` |
| `report_blocker` | `ticket_replies/create.php` | `executor` |
| `request_approval` | `task_approvals/create.php` | `executor` |
| `create_document` | `documents/create.php` | `orchestrator` |
| `update_document` | `documents/update.php` | `orchestrator` |
| `create_credential` | `credentials/create.php` | `orchestrator` |
| `update_credential` | `credentials/update.php` | `orchestrator` |

**`complete_task` es el unico plan de dos pasos**: primero deja la nota de evidencia y despues marca
la tarea. Los dos pasos comparten la misma reserva y el mismo `operation_id`, y si el segundo falla
el primero **no se deshace**: ITFlow no tiene transacciones, asi que la operacion queda registrada
como incompleta en vez de fingir que no paso nada. Un revisor deberia mirar exactamente eso.

## Lo que el servidor hace alrededor de cada escritura

1. `prepare` construye el cuerpo y lo valida.
2. Se comprueba el alcance de la identidad contra el cliente, el proyecto y el ticket reales,
   **leidos de ITFlow**, no tomados de los argumentos.
3. `precheck` vuelve a leer el estado y rechaza si la precondicion ya no se cumple.
4. La reserva y su fila de auditoria se escriben en **una sola transaccion** local, antes del POST.
5. Se hace el POST. **Nunca se reintenta.**
6. Se **relee** la entidad para verificar el efecto. Si la relectura no confirma, el resultado es
   `unknown`, no un exito.
7. Se cierra la auditoria con el resultado.

## Dos cosas que un revisor deberia saber de ITFlow

- **ITFlow devuelve todos los escalares de una lectura como cadenas de texto.** Fue el origen de tres
  defectos (ERR-051, ERR-054, ERR-056). Hoy hay un unico parser, `as_itflow_id` en `entities.py`.
- **Una credencial pertenece a un cliente y a nada mas fino.** No hay proyecto que acotar, y de ahi
  sale el riesgo abierto S-22.
