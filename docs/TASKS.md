# Lista de tareas — Miautrix ITFlow MCP v0.1

Fuente: [definición del proyecto](Miautrix-ITFlow-MCP-Project-v0.1.md), sección 8. Gestión: [PROJECT_MANAGEMENT.md](PROJECT_MANAGEMENT.md).

Actualizado: 2026-12-10

**Estados:** `planned` · `ready` · `in_progress` · `blocked` · `review` · `done`.
Una tarea pasa a `done` solo con evidencia enlazada y revisión del arquitecto. Solo el arquitecto edita este archivo; los agentes informan en su reporte.

## Resumen

| ID | Trabajo | Responsable | Depende de | Estado |
|---|---|---|---|---|
| 0.0 | Estructura de gestión del proyecto | Arquitecto | — | done |
| 0.1 | Auditoría upstream, versión ITFlow, endpoints, ADR | Arquitecto | — | done |
| 0.2 | Modelos, schemas, política y convenciones | Arquitecto | 0.1 | done |
| 1.1 | Cliente HTTP, errores, paginación, TLS | Codex A | 0.2 | done |
| 1.2 | Identidad, policy, auditoría, idempotencia SQLite | Codex B | 0.2 | done |
| 1.3 | Estructura MCP, stdio/HTTP, packaging | Codex C | 0.2 | done |
| 1.4 | Servidor ITFlow simulado para los tests | Codex D | 0.2 | done |
| 1.4b | Instalación, rollback, runbook y plan UAT | Codex E | 0.2 | in_progress |
| 2.0 | Banco de pruebas común de las herramientas | Codex D + Sonnet | 1.2, 1.3, 1.4 | done |
| 2.1 | Proyectos, clientes, progreso, plantillas | Codex A + C | 1.1, 1.2 ¹ | done |
| 2.2 | Tickets, notas, horas, bloqueo | Codex B | 1.1, 1.2 | done |
| 2.3 | Tareas, gates, validación de cierre | Codex A | 1.1, 1.2 | done |
| 2.4 | Documentos, filtros y privacidad | Codex D | 1.1, 1.2 | done |
| 3.1 | Integración y revisión de seguridad | Arquitecto + Codex | 1.3, 1.4, 2.1–2.4 | in_progress |
| 3.2 | Instalación LXC y smoke tests | Codex | 3.1 | planned |
| 3.3 | UAT en proyecto piloto y autorización de producción | Owner | 3.2 | planned |

¹ La definición solo lista 1.1. Se añade 1.2 porque `create_project`, `update_project` y `apply_project_template` son mutaciones y necesitan policy, auditoría e idempotencia (decisión D-04).

## Fase 0 — Definición

### 0.0 Estructura de gestión
- [x] Leer la definición v0.1
- [x] Lista de tareas, changelog, registro de errores, plan de gestión
- [x] `vault/` creado e ignorado en git
- [x] Owner aprueba el plan (gate G0, 2026-12-10)

### 0.1 Auditoría y ADR
- [x] Auditar `asrrin29/itflow-mcp-server`: licencia, acoplamiento, herramientas sensibles, versión de API
- [x] Confirmar la versión de ITFlow instalada: 26.09.3, commit `dbf143d`, base de datos 2.7.8
- [x] Comparar su API con la versión actual (26.12.9, commit `3086ada`): ver B-02
- [x] Contrastar los endpoints de la sección 5 con la documentación oficial y el código de ITFlow de esa versión
- [x] Confirmar soporte de `client_id=0`: lecturas en vivo; escritura, en código
- [x] Confirmar permisos mínimos: Support Modify y Client Read
- [x] Documentar efectos secundarios: correos, SMS, plantillas y enlaces sin login
- [x] `docs/ADR-001.md`: adaptador propio, aprobado por el owner
- [x] Matriz de endpoints reales en `docs/API-CONTRACT.md`, marcando cada fila como verificada en vivo, en código o solo en documentación

**Aceptación:** ADR firmado por el owner y matriz con fuente por cada endpoint.

### 0.2 Contratos
- [x] Modelos Pydantic de entrada y salida para las 26 herramientas
- [x] Formato común de respuesta y catálogo de códigos de error
- [x] Matriz rol × herramienta (reader, orchestrator, executor, owner)
- [x] Interfaces entre módulos: cliente HTTP, policy, idempotencia, auditoría, registro de herramientas
- [x] Mapeo de estados semánticos a estados de ticket existentes
- [x] Estructura de carpetas y propiedad de archivos por agente
- [x] `docs/SECURITY.md` con modelo de amenazas
- [x] `AGENTS.md` con reglas para los agentes Codex
- [x] Commit base para crear los worktrees

**Aceptación:** contratos congelados (gate G1). Lo no verificado en vivo queda marcado como provisional.

## Fase 1 — Fundaciones (en paralelo)

### 1.1 Cliente HTTP — Codex A
- [x] HTTPX con `X-API-Key`, TLS validado y timeouts
- [x] Interpretar HTTP y el campo `success`, incluido el string `True`/`False`
- [x] Errores: 400, 401/403, 404, 429, 5xx, timeout, JSON inválido
- [x] Reintento con backoff solo en GET; nunca en POST
- [x] Paginación y normalización de IDs y `count`

**Aceptación:** tests de contrato simulados en verde. Cubre A11 y A13. Revisado por Sonnet en tres rondas; commit `b2b9e36`.

Pendiente menor: tres pruebas (tope total en POST, tope total con fallos rápidos y límite superior de enteros). El comportamiento ya se comprobó a mano; se añaden en 2.1.

### 1.2 Identidad, policy, auditoría, idempotencia — Codex B
- [x] Identidad autenticada; nunca tomada de los argumentos
- [x] Allowlist de clientes y proyectos, y permisos por rol
- [x] SQLite con migraciones: `pending`, `succeeded`, `failed`, `unknown`
- [x] Reserva transaccional antes del POST y rechazo si cambia el hash
- [x] Auditoría con redacción de texto sensible
- [x] Recuperación de operaciones pendientes tras reinicio

**Aceptación:** tests negativos y de concurrencia en verde. Cubre A10, A12, A15 y A17. Revisado por Sonnet en tres rondas; commit `b746415`.

El tope del apagado con SQLite ocupado se corrigió en `9dde02b`. Faltan dos pruebas menores (`write_confirmed`), que se añaden en 2.2.

### 1.3 Estructura MCP — Codex C
- [x] Servidor con SDK oficial, stdio y Streamable HTTP
- [x] Autenticación y validación de origen en HTTP; bind a localhost por defecto
- [x] TLS y filtro de equipos permitidos para el uso en la LAN (D-16, D-17)
- [x] `itflow_health`
- [x] `pyproject.toml`, lockfile, `.env.example` y wheel
- [x] Composición con los módulos reales y pruebas de extremo a extremo (gate G2)

**Aceptación:** `tools/list` y `tools/call` responden con mock. Cubre A01 en simulación.

### 1.4 ITFlow simulado — Codex D
- [x] Respuestas por endpoint según la matriz 0.1 y el código PHP de ITFlow
- [x] Rechaza lo mismo que ITFlow: campos obligatorios, permisos y referencias inexistentes

**Aceptación:** un MCP con errores de contrato falla contra el simulador. Revisado por Sonnet en tres rondas; commit `31401fb`.

### 1.4b Operación y UAT — Codex E
- [x] Instalador idempotente, unit systemd, actualización y rollback (1.4c, `cf6db64`): aceptado tras doce rondas y doce revisiones independientes; `start` idempotente, rotaciones TLS atómicas, 20 ciclos de upgrade con rollback verificados
- [x] Certificado para la LAN (D-16) y filtro de equipos aplicado por el MCP (D-17): resuelto con el certificado de origen de Cloudflare (D-23) y `--allowed-sources`
- [x] Runbook para el owner: `docs/RUNBOOK.md`, con las recuperaciones de ERR-035 y ERR-038 y las mediciones de interrupción del upgrade
- [x] `docs/UAT.md` con los casos A01–A18 en el orden de D-08, y `docs/UAT-CHECKLIST.md` para marcarlos

**Aceptación:** scripts probados en Debian 13 de prueba y runbook revisado. Nada se ejecuta en el servidor del owner.

## Fase 2 — Herramientas (en paralelo)

### 2.1 Proyectos y clientes — Codex A
- [x] `list_clients`, `list_projects`, `get_project`, `list_project_tickets`, `get_project_status`
- [x] `create_project`, `update_project`, `apply_project_template`

Cubre A02, A04 y A09.

### 2.2 Tickets — Codex B
- [x] `get_ticket`, `create_work_package`, `update_work_package`, `resolve_work_package`
- [x] `add_internal_note`, `log_work`, `report_blocker` (siempre Internal)

Cubre A03, A05 y A06.

### 2.3 Tareas y gates — Codex A
- [x] `list_tasks`, `create_task`, `update_task`, `complete_task`
- [x] `request_approval`, `get_approval_status`
- [x] `prepare_project_closure` (sin mutar)

Cubre A03, A07 y A14.

### 2.4 Documentos — Codex D
- [x] `list_documents`, `create_document`, `update_document`
- [x] Filtro por cliente y proyecto, y verificación de visibilidad

Cubre A08 y A18.

**Aceptación de fase 2:** tests por herramienta en verde, incluidos rol no autorizado y acceso cruzado.

## Fase 3 — Integración y entrega

### 3.1 Integración
- [x] Integrar ramas y resolver conflictos (`cf6db64`: el instalador 1.4c entra en `main` tras doce rondas y doce revisiones)
- [x] Revisión de seguridad y de dependencias (sin vulnerabilidades conocidas el 2026-12-11; 3.1b cerrado en `ff6914e` tras cinco rondas y cuatro revisiones independientes)
- [x] Suite completa en verde sobre el árbol fusionado el 2026-12-12: 1071 pasadas, 17 omitidas; ruff, formato y mypy limpios
- [x] Licencia AGPL-3.0-or-later (D-22), avisos de terceros verificados desde los metadatos instalados y sección de licencia en el README
- [x] `PROJECT.md`, `LICENSE` y `THIRD-PARTY-NOTICES.md`
- [x] Entregables de la sección 10: wheel, sdist, ZIP fuente, `SHA256SUMS` verificado y `docs/RELEASE-NOTES.md` (2026-12-12, `2e966ef`). Los binarios quedan en `dist/release/`, fuera de git

### 3.2 Instalación de pruebas
No hay sandbox de ITFlow: se aplica D-08.
- [x] Reconocimiento del LXC en solo lectura (2026-12-11): Debian 13, Python 3.13.5, systemd 257, MariaDB 11.8.6, 2 vCPU, 1,0 GiB RAM, 8,9 GB libres, puerto 8765 libre, ITFlow 26.12.9 en `/var/www/flow.miautrix.tech`
- [x] 3.1c lado MCP: HTTP solo en loopback con `Host` validado (D-20) y oyente que exige certificado (D-21); `32df792`, aceptado tras dos rondas
- [x] 3.1c lado instalador, primera versión con certbot: entregada en `6dbac9b` y revisada; tres fallos altos llevaron a cambiar el mecanismo (D-23)
- [x] 3.1c lado instalador, versión definitiva (D-23): `configure-public-tls --cert --key`, aviso de caducidad en `status` y `check`, y confianza por proceso en los clientes soportados. Hermes queda fuera por D-24
- [x] El owner creó el registro A en modo DNS only (2026-12-11)
- [x] El owner creó el certificado de origen para `mcp-flow.miautrix.tech` y lo guardó en el vault el 2026-12-11. Caduca en 2041, no en 730 días: queda abierto si lo reemite a 2 años
- [x] Colocar los dos PEM en el contenedor. Hecho el 2026-12-12: la clave privada se transfirió por tubería directa sobre SSH, nunca se leyó ni se imprimió, se comprobó que el par coincide comparando hashes de clave pública, y la copia de `/root` se borró con `shred`
- [x] Instalar el MCP en el mismo LXC de ITFlow (D-15), en modo solo lectura. Hecho el 2026-12-12 en 10.11.1.30: `preflight` pasa, aislamiento verificado en el namespace real, TLS en LAN sobre 10.11.1.30:8765, `MCP_READ_ONLY=true`, 26 herramientas, `itflow_health` con los seis endpoints de lectura disponibles
- [ ] Backup de ITFlow confirmado por el owner antes de cualquier escritura
- [x] Smoke tests de lectura con Claude Code y Codex, con sus tokens. Hechos el 2026-12-12 por el túnel: Claude Code reporta `Connected`; Codex expone las **26** herramientas en sesión y `itflow_health` confirma ITFlow accesible en solo lectura. Las herramientas de mutación aparecen en el catálogo y el modo las bloquea, que es el comportamiento previsto
- [ ] Smoke tests de **escritura**, cuando se habiliten: requieren el respaldo de ITFlow y el proyecto piloto. Hermes queda fuera de v1.0 (D-24) y Windmill solo si hay cliente disponible. Nota original: Hermes queda fuera de v0.1 (D-24) y Windmill solo si hay cliente disponible. El handshake MCP, `tools/list` y `itflow_health` ya se probaron contra el servidor real desde un cliente HTTP
- [x] Documentación de la versión 1.0.0: guía paso a paso para no técnicos, README, PROJECT.md, notas de versión, changelog, registro de errores con los 43 defectos y sus arreglos, y la decisión D-26 sobre el número de versión
- [x] Publicar 1.0.0 y actualizar la instalación del LXC a esa versión. El `upgrade` queda probado en el servidor real: respaldo previo, `--dry-run`, upgrade, servicio activo y sano, y `serverInfo` reportando `1.0.0`
- [x] Publicar **1.0.1** y actualizar la instalación del LXC. Hecho el 2026-12-12: arreglos de diagnóstico de ERR-049 y ERR-050, respaldo previo, `upgrade` con código 0 a `release-069568e86ed9af86`, y los dos campos nuevos comprobados en producción (`mcp_version: 1.0.1`, `reads_authorized: true`, `effective_client_ids: [0, 1]`). La sesión de Claude Code siguió conectada durante el upgrade
- [x] Ampliar el alcance de lectura al cliente 1, aprobado por el owner el 2026-12-12. `list_clients` devuelve «Miautrix.tech» y `MCP_READ_ONLY` sigue en `true`
- [x] Rotar el token Bearer de `codex-reader`, a petición del owner el 2026-12-12. El nuevo está en `/root/mcp-tokens.txt` (`0600`); el anterior devuelve 401, comprobado. Su valor nunca pasó por el transcript
- [ ] **El owner pega el token nuevo de `codex-reader`** en `~/.codex/config.toml`, bajo `[mcp_servers.miautrix_itflow.http_headers]`. Hasta entonces Codex dará 401
- [ ] **Rotar la API key de ITFlow.** Su valor llegó al transcript. No se puede hacer desde el agente: ITFlow no expone ningún endpoint para crear claves, se emiten desde su interfaz web. El procedimiento está en `docs/INSTALL-APPROVAL.md`
- [x] Publicar **1.0.2** e instalarla. Hecho el 2026-12-12: arreglo de ERR-051, el defecto más grave del proyecto. Medido en el servidor: una escritura en modo solo lectura devuelve `forbidden` y deja fila de auditoría `denied|forbidden`, que antes no existía
- [x] Crear la identidad `claude-orchestrator` (`client_ids = [1]`, `project_ids = []`), a petición del owner el 2026-12-12. Token en `/root/mcp-tokens.txt`, sin pasar por el transcript
- [ ] **El owner da el `project_id` del proyecto piloto**, para añadirlo a `project_ids` de esa identidad: una línea y una recarga, sin token nuevo
- [ ] Probar `rollback` en el LXC del owner. En laboratorio está verificado: 20 ciclos de upgrade con rollback, más `rollback --preview` y `--yes`. El respaldo de destino está disponible en el servidor

### 3.4 Versión 1.5 — panel de administración
- [x] Definición aprobada en sus tres ejes por el owner el 2026-12-12, en `docs/GUI-1.5.md`, con D-28 a D-34
- [x] El owner respondió las cuatro preguntas abiertas el 2026-12-12: multiusuario solo de administradores con `admin_audit`, misma base, sin contenido de tickets, y sin 1.2–1.4. Añadió la migración de TOML a SQLite, el cifrado en reposo y la configuración de ITFlow editable desde el panel
- [x] Definición reescrita completa con esas respuestas, D-35 a D-41, y 30 criterios de aceptación G01–G30
- [ ] Dos preguntas menores abiertas: recuperación de contraseña por correo (hoy no la hay, y pediría SMTP) y cuántos administradores crear al principio
- [ ] Revisión independiente de la definición **antes** de escribir código. Un panel que puede habilitar escritura en producción merece el mismo trato que tuvo el instalador
- [ ] Decidir si las mitigaciones de la sección 11 (Cloudflare Access, TOTP, cerradura dura en `server.env`) entran en 1.5 o después
- [ ] Construir. **No empieza antes de que 1.0.x esté aceptado**

### 3.3 UAT (owner)
- [ ] Ejecutar A01–A18 sobre el proyecto piloto con evidencia
- [ ] Aceptación explícita y autorización de producción

## Bloqueos

| ID | Bloqueo | Afecta a | Necesita |
|---|---|---|---|
| B-01 | **Resuelto 2026-12-10.** URL y key recibidas; lectura comprobada | — | — |
| B-03 | **Cerrado 2026-12-10.** El owner decide usar su propio usuario (D-13) | — | — |
| B-02 | **Resuelto 2026-12-10.** ITFlow actualizado a 26.12.9, base 4.6.7 | — | — |

El resto de 0.1 avanza con documentación y código público. Los mocks no cuentan como aceptación.
