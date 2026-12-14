# Diferencias entre 1.5.0 y 1.6.1

> **Al dia 2026-12-13: 1.6.1 esta instalada en produccion** (`release-fafe483431e36831`).
> Este documento se conserva como el diff que respaldo la decision.

| | |
|---|---|
| En produccion hoy | **1.5.0**, instalada el 2026-12-13 |
| En `main`, empaquetada y verificada | **1.6.1**, bundle `dist/release-1.6.1`, 39/39 hashes `OK` con salida 0 |
| **1.6.0** | **no se instala**: lleva ERR-064, una regresion del propio 1.6.0 |
| Cambio de esquema de base | **ninguno**. `user_version` sigue en 5 |
| Migracion de datos | **ninguna**. Ya corrio al instalar 1.5.0 |
| Dependencias de **produccion** | **sin cambios**. El wheel y el bundle dependen solo de `[project.dependencies]`, que no se toco |
| Dependencias de **desarrollo** | se anade `playwright` (y `greenlet`, su transitiva) para las pruebas en navegador. **No entra en el wheel ni en el bundle**, comprobado: el bundle lleva los mismos 39 ficheros |
| Riesgo del upgrade | normal: solo cambia el release. Sigue sin haber rollback por D-36 |

## Lo que cambia para quien usa el sistema

**Agentes (Claude Code y Codex): nada.** No se anade, se quita ni se modifica ninguna herramienta
MCP, ningun argumento y ningun endpoint de ITFlow. Las 26 herramientas activas siguen igual.

**Panel:** tres pantallas nuevas o rehechas.

- **Identidades MCP**, que antes solo existia como API: listar, acunar —con el token visible una
  sola vez—, revocar y rotar la API key de ITFlow por identidad.
- **Configuracion**, que antes solo existia como API: lo editable editable, y los techos duros
  visibles y explicados como techos. Avisa antes de intentarlo de que cambiar la direccion de
  ITFlow obliga a reintroducir la API key, y dice por que no hay boton de reiniciar.
- **Auditoria** como tabla con paginacion y busqueda **filtrada en el servidor**, en lugar del
  volcado de JSON que hay hoy.

**Instalador:** dos mensajes dejan de inducir a error.

- **ERR-060**: `status` anunciaba `rollback-target-backup=available` mientras el instalador rechaza
  cualquier `rollback` por debajo de 1.5.
- **ERR-061**: `admin-create` aplanaba cualquier fallo a «invalid input», dejando a quien ya es root
  sin saber si fue la longitud de la contrasena o que las dos entradas no coincidian.
- **ERR-062**: `admin-create` con el servicio activo decia solo «could not be created safely». Ahora
  nombra la causa y da los tres comandos.

**Panel, corregido en 1.6.1:**

- **ERR-064**: en 1.6.0 una contrasena equivocada dejaba la pagina de ingreso **muda** y lanzaba una
  excepcion en el navegador. Encontrado por la primera prueba en navegador real. Si se hubiera
  instalado 1.6.0, el sintoma habria sido indistinguible de ERR-063 para quien lo sufriera.

## Lo que NO cambia, y conviene decirlo

- `admin-create` **sigue exigiendo el servicio detenido**. Lo que cambia es que ahora lo dice; el
  requisito es consecuencia de un proceso por base de datos y se queda.
- **Nadie ha ejercitado la recuperacion desde snapshot.** Movido a 2.0 por D-65.
- **El panel expuesto sigue con una sola puerta.** La segunda barrera se movio a 2.0 por D-65.
- S-22 y S-23 siguen abiertos.
- Las herramientas de credenciales siguen inertes.
- El certificado sigue emitido hasta 2041.

## Ficheros tocados

```
 CHANGELOG.md                              |  22 ++
 deploy/mcp_deploy.py                      |  25 +-
 docs/ERROR_LOG.md                         |   4 +
 docs/GUI-1.5.md                           |   7 +
 docs/INSTALL-APPROVAL.md                  | 115 +++++++++
 docs/RELEASE-NOTES.md                     |  17 ++
 docs/RUNBOOK.md                           |  43 ++++
 docs/SECURITY.md                          |   1 +
 pyproject.toml                            |   2 +-
 src/miautrix_itflow_mcp/__init__.py       |   2 +-
 src/miautrix_itflow_mcp/__main__.py       |  13 +-
 src/miautrix_itflow_mcp/panel.py          |  93 ++++++-
 src/miautrix_itflow_mcp/static/index.html |  89 ++++++-
 src/miautrix_itflow_mcp/static/panel.js   | 389 ++++++++++++++++++++++++++++--
 tests/deploy/test_mcp_deploy.py           |  41 ++++
 tests/panel/panel_ui_harness.cjs          | 236 ++++++++++++++++++
 tests/panel/test_admin_create.py          |  33 ++-
 tests/panel/test_panel.py                 |  64 +++++
 tests/panel/test_panel_ui.py              |  23 ++
 tests/panel/test_round4.py                |  16 ++
 uv.lock                                   |   2 +-
 21 files changed, 1194 insertions(+), 43 deletions(-)
```
