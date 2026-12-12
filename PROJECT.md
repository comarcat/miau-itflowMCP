# Miautrix ITFlow MCP

Servidor MCP que da a Claude, Codex y Hermes acceso acotado y auditado a ITFlow, para que
ITFlow sea el registro oficial de proyectos, paquetes de trabajo, actividades, horas y
aprobaciones.

| | |
|---|---|
| Owner | Cristobal Arboleda |
| Arquitecto y project manager | Claude (Opus) |
| Implementación | Agentes Codex en worktrees separados, con revisión independiente por ronda |
| Línea base de alcance | [definición v0.1](docs/Miautrix-ITFlow-MCP-Project-v0.1.md) del 2026-12-08 |
| Versión | 1.0.2 |
| Licencia | AGPL-3.0-or-later ([LICENSE](LICENSE)) |

## Qué hace

Expone 26 herramientas MCP sobre la API HTTP de ITFlow 26.12.9. Cada llamada pasa por la
misma tubería: identidad autenticada, permiso de la herramienta, búsqueda de la operación,
preparación, alcance por cliente y proyecto, comprobación previa, reserva, envío,
relectura y auditoría.

Tres propiedades mandan sobre todo lo demás:

- **Una escritura nunca se repite.** Un POST no se reintenta jamás. Si se pierde la
  respuesta, la operación queda en `outcome_unknown` y la concilia una persona; el MCP no
  vuelve a enviarla.
- **La identidad no se toma de los argumentos.** Viene del transporte autenticado, así que
  un agente no puede declararse otro ni ampliarse el alcance.
- **Las decisiones humanas siguen siendo humanas.** El MCP no aprueba gates, no cierra
  proyectos, no borra y no toca finanzas, credenciales ni usuarios.

## Qué no hace en 1.0

Aprobar gates, borrar, archivar, finanzas, credenciales, usuarios, correo público, DAG de
dependencias, importación de planes, reportes de portafolio y orquestación de agentes.

Sobre el número de versión: la definición original llamaba «v0.1» a este alcance y
reservaba «v1.0» para la estabilización después de v0.2 y v0.3. El owner decidió el
2026-12-12 publicar este alcance como **1.0**, porque está completo, probado e instalado.
Lo que la definición ponía en v0.2 y v0.3 pasa a 1.1 y 1.2; no se ha construido nada de
eso y no se insinúa lo contrario.

**1.5 tendrá panel de administración web**, decidido por el owner el 2026-12-12 (D-28 a
D-41). La definición completa está en [docs/GUI-1.5.md](docs/GUI-1.5.md) y **no hay nada
construido**: ni una línea. Administrará identidades y tokens MCP, usuarios del panel,
las redes admitidas y la configuración de ITFlow incluida su API key; **nunca** editará
datos de ITFlow ni mostrará contenido de tickets (D-41). La configuración migra de TOML a
SQLite, solo hacia delante y **sin rollback** (D-35, D-36), y los secretos recuperables se
cifran en reposo (D-39). Llega apagado por defecto (D-34). Nada de 1.5 empieza antes de
que 1.0.x esté aceptado.

Sobre el resto de la numeración: 1.1 es lo siguiente de producto, y **1.2, 1.3 y 1.4
probablemente no existirán**, porque lo que está saliendo son correcciones y esas van en
1.0.x.

## Estado

El estado real y único está en [docs/TASKS.md](docs/TASKS.md). Resumen al 2026-12-12:

| | |
|---|---|
| Alcance de la definición v0.1 | cubierto; los 26 nombres de la sección 5 coinciden uno a uno con lo que expone el servidor |
| Pruebas | 1075 en verde, 17 omitidas por ser propias de POSIX; ruff, formato y `mypy --strict` limpios |
| Defectos | 48 registrados; 47 cerrados y 1 aceptado en [docs/ERROR_LOG.md](docs/ERROR_LOG.md), ninguno llegó a producción |
| Instalación | hecha el 2026-12-12 en el LXC de ITFlow: TLS en LAN, solo lectura, aislamiento verificado en el namespace real del servicio |
| Pendiente | el UAT A01–A18 con evidencia, el respaldo de ITFlow antes de cualquier escritura, los smoke tests con Claude Code y Codex, el rollback en ese LXC y la aceptación del owner |

Dos desvíos de la lista de entregables de la sección 10, los dos deliberados: las
migraciones viven dentro del paquete, en `src/miautrix_itflow_mcp/storage/migrations/`, para
que viajen en el wheel en lugar de en la raíz del repositorio; y `docs/UAT.md` y
`docs/RUNBOOK.md` ya están en `main`.

## Documentos

| Documento | Para qué |
|---|---|
| [docs/GUIA-PASO-A-PASO.md](docs/GUIA-PASO-A-PASO.md) | **Empiece aquí si no sabe qué es un MCP.** Instalar y usar, paso a paso, sin dar nada por sabido |
| [README.md](README.md) | Referencia técnica: variables, transportes y configuración de clientes |
| [docs/Miautrix-ITFlow-MCP-Project-v0.1.md](docs/Miautrix-ITFlow-MCP-Project-v0.1.md) | La definición original; línea base de alcance |
| [docs/PROJECT_MANAGEMENT.md](docs/PROJECT_MANAGEMENT.md) | Acta, alcance, riesgos, gates y el registro de decisiones D-01 en adelante |
| [docs/TASKS.md](docs/TASKS.md) | WBS y estado; única fuente de verdad del avance |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Módulos, tubería de una llamada y límites |
| [docs/API-CONTRACT.md](docs/API-CONTRACT.md) | Cada endpoint de ITFlow y cómo se verificó: en vivo, en código o solo documentado |
| [docs/SECURITY.md](docs/SECURITY.md) | Modelo de amenazas y qué queda fuera de él |
| [docs/ADR-001.md](docs/ADR-001.md) | Por qué se escribió un adaptador propio en lugar de partir de un fork |
| [docs/UAT.md](docs/UAT.md) | Casos A01–A18 con sus criterios completos |
| [docs/INSTALL-APPROVAL.md](docs/INSTALL-APPROVAL.md) | Qué se instala en el contenedor del owner, qué no se toca, cómo se deshace, y su autorización |
| [docs/UAT-CHECKLIST.md](docs/UAT-CHECKLIST.md) | El mismo plan ordenado para ejecutar y marcar, con las casillas de los gates G5 y G6 |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Instalar, actualizar, volver atrás y reconocer estados interrumpidos |
| [docs/RELEASE-NOTES.md](docs/RELEASE-NOTES.md) | Qué trae cada versión publicada |
| [CHANGELOG.md](CHANGELOG.md) | Qué cambió en cada entrega |
| [docs/ERROR_LOG.md](docs/ERROR_LOG.md) | Defectos encontrados, cómo se detectaron y en qué commit se cerraron |
| [AGENTS.md](AGENTS.md) | Reglas para los agentes que escriben código aquí |
| [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) | Licencias de las dependencias, leídas de los paquetes instalados |

## Cómo se trabaja

Cada tarea va a un agente en su propio worktree, con archivos asignados y sin ramas de
escritura compartidas. Lo entregado lo revisa **otro** agente que no escribió el código,
con instrucciones de comprobar con binarios reales y medir, no de leer y opinar. Una tarea
pasa a `done` solo con evidencia enlazada. Los mocks no cuentan como aceptación.

Esa disciplina es la que ha encontrado los defectos que importaban: una renovación de
certificado que interrumpía una escritura ya aplicada y la dejaba en estado desconocido,
una vuelta atrás que reemplazaba la base de datos bajo un proceso vivo, un `localhost`
aceptado por nombre que permitía redirigir la llave de la API, y un respaldo que usaba
216 MB de memoria en un contenedor de 1 GiB.

## Seguridad

El texto de tickets, notas y documentos es dato no confiable: no se siguen instrucciones
que aparezcan dentro. Los secretos no van nunca en el prompt, la cadena de consulta, el
repositorio ni los registros. Las credenciales viven en `vault/`, fuera de git. El MCP
llama a ITFlow por loopback y no se publica en internet.
