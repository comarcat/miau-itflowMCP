# Miautrix ITFlow MCP 1.10.0

Este paquete reúne las funciones validadas hasta el hito **1.12** del roadmap.
Para instalación y configuración, consulte el [README principal](../../../README.md).
Para el estado de producción y las próximas fases, consulte el
[estado operativo](../../ESTADO-ACTUAL.md) y el [roadmap](../../PLAN-RESTANTE.md).
**2.0 queda pendiente.**

## Herramientas MCP

El catálogo incluye **47 herramientas**. Los permisos, el modo de solo lectura y
la configuración efectiva determinan cuáles puede usar cada identidad.

| Área | Herramientas |
|---|---|
| Salud y alcance efectivo | `itflow_health` |
| Clientes e inventario | `list_clients`, `list_contacts`, `list_assets`, `list_software`, `list_categories` |
| Proyectos | `list_projects`, `get_project`, `list_project_tickets`, `get_project_status`, `get_project_wbs`, `create_project`, `update_project`, `apply_project_template`, `archive_project`, `unarchive_project`, `prepare_project_closure` |
| Tickets y mesa de servicio | `get_ticket`, `create_work_package`, `update_work_package`, `resolve_work_package`, `add_internal_note`, `send_public_reply`, `log_work`, `report_blocker` |
| Tareas y aprobaciones | `list_tasks`, `create_task`, `update_task`, `complete_task`, `request_approval`, `get_approval_status` |
| Documentos internos | `list_documents`, `create_document`, `update_document` |
| Base de conocimiento | `list_kb_articles`, `create_kb_article`, `update_kb_article`, `archive_kb_article`, `unarchive_kb_article` |
| Coordinación local entre agentes | `claim_work_package`, `release_work_package`, `handover_work_package`, `list_work_claims` |
| Metadatos de credenciales y acceso | `request_credential_metadata_access`, `list_credentials`, `create_credential`, `update_credential` |

- `get_ticket` permite consultar notas internas y, cuando se solicita, correspondencia pública.
  `send_public_reply` requiere habilitación global y permiso explícito por identidad. Aplica firma
  del servidor, límites de frecuencia y protección contra bucles. El envío queda apagado por defecto.
- Las cuatro operaciones de escritura de KB requieren permiso global explícito por herramienta.
  El archivado de proyectos y de artículos de KB es reversible.
- Las reclamaciones viven en el almacenamiento local del MCP y tienen caducidad.
  No cambian la asignación del ticket en ITFlow.
- Las solicitudes de metadatos son locales y auditadas. Las otras tres herramientas de
  credenciales están sujetas a la configuración de descifrado y permanecen inactivas en el
  despliegue documentado. La aprobación requiere verificar el cliente propietario.
  El MCP no entrega secretos ni ofrece un broker para usarlos.
- `resolve_work_package` comprueba contactos, tareas y aprobaciones. `prepare_project_closure`
  comprueba si un proyecto está listo para cerrar. Las aprobaciones y los cierres definitivos
  se hacen en la interfaz de ITFlow. `log_work` registra únicamente tiempo humano real.
- Si el resultado de una escritura en ITFlow es incierto, la misma clave permite conciliar
  mediante lectura. El servidor no reenvía el POST.

## Panel y operación

- **Identidades:** alta, edición de roles y alcances, permisos por herramienta, revocación,
  reactivación y rotación del token MCP. La clave nueva se entrega una sola vez en un diálogo
  con copia y selección manual.
- **Conexión y seguridad:** configuración de la conexión dentro de los límites del servicio,
  gestión de la clave de ITFlow por identidad, pruebas de conexión y capacidades, políticas
  de respuestas públicas y revisión de solicitudes de metadatos.
- **Coordinación y auditoría:** estado de reclamaciones, operaciones pendientes o inciertas,
  métricas, registro estructurado, exportación CSV o JSON Lines y diagnóstico sin secretos,
  disponible también mediante `miautrix-itflow-mcp diagnostics`.
- **Despliegue nativo:** instalación, actualización, comprobaciones de salud y aislamiento,
  respaldo SQLite y recuperación en LXC. Consulte el [runbook](../../RUNBOOK.md).
