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
| Versión | 0.1.0.dev0 |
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

## Qué no hace en v0.1

Aprobar gates, borrar, archivar, finanzas, credenciales, usuarios, correo público, DAG de
dependencias, importación de planes, reportes de portafolio y orquestación de agentes.

## Estado

El estado real y único está en [docs/TASKS.md](docs/TASKS.md). Resumen al 2026-12-11:
fases 0, 1 y 2 completas salvo el instalador; 1051 pruebas en verde en `main`; el
instalador y el despliegue TLS en revisión; la instalación en el contenedor del owner y el
UAT A01–A18 pendientes y sujetos a su autorización escrita.

Nada se ha ejecutado en el servidor del owner más allá de reconocimiento de solo lectura.

## Documentos

| Documento | Para qué |
|---|---|
| [README.md](README.md) | Instalar, configurar y conectar un cliente |
| [docs/Miautrix-ITFlow-MCP-Project-v0.1.md](docs/Miautrix-ITFlow-MCP-Project-v0.1.md) | La definición original; línea base de alcance |
| [docs/PROJECT_MANAGEMENT.md](docs/PROJECT_MANAGEMENT.md) | Acta, alcance, riesgos, gates y el registro de decisiones D-01 en adelante |
| [docs/TASKS.md](docs/TASKS.md) | WBS y estado; única fuente de verdad del avance |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Módulos, tubería de una llamada y límites |
| [docs/API-CONTRACT.md](docs/API-CONTRACT.md) | Cada endpoint de ITFlow y cómo se verificó: en vivo, en código o solo documentado |
| [docs/SECURITY.md](docs/SECURITY.md) | Modelo de amenazas y qué queda fuera de él |
| [docs/ADR-001.md](docs/ADR-001.md) | Por qué se escribió un adaptador propio en lugar de partir de un fork |
| docs/UAT.md | Casos A01–A18 con sus criterios completos. _Llega a `main` con el instalador_ |
| [docs/INSTALL-APPROVAL.md](docs/INSTALL-APPROVAL.md) | Qué se instala en el contenedor del owner, qué no se toca, cómo se deshace, y su autorización |
| [docs/UAT-CHECKLIST.md](docs/UAT-CHECKLIST.md) | El mismo plan ordenado para ejecutar y marcar, con las casillas de los gates G5 y G6 |
| docs/RUNBOOK.md | Instalar, actualizar, volver atrás y reconocer estados interrumpidos. _Llega a `main` con el instalador_ |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | Qué cambió en cada entrega |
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
