# Pasos manuales — lo que el MCP no puede hacer y hay que hacer a mano

Version 1.8. Criterio W05 del plan 1.8.

Este documento existe porque un agente que recibe «no encontrado» no distingue entre
tres cosas muy distintas: que el objeto no existe, que esta fuera de su alcance, o que
**ITFlow no publica endpoint para eso**. Las dos primeras son correctas y deliberadas.
La tercera no es un fallo del agente ni del servidor, y hasta ahora no estaba escrita en
ningun sitio donde alguien la fuera a leer.

El panel muestra la misma tabla en **API capabilities**, por identidad, junto al estado
real de cada endpoint de lectura.

---

## 1. Fases de proyecto

**Que falta.** ITFlow no tiene ningun endpoint de fases en `api/v1`. Comprobado contra
el codigo de ITFlow, no deducido: las fases se leen dentro de `projects/read.php` en el
campo `phases`, se asignan a un ticket con `ticket_project_phase_id`, y la pertenencia
la valida ITFlow en `tickets/ticket_model.php:117-134`.

**Que si puede el MCP.**

| Accion | Herramienta | Estado |
|---|---|---|
| Leer las fases de un proyecto | `get_project` | Disponible |
| Leer el arbol completo por fases | `get_project_wbs` | Disponible desde 1.8 |
| Mover un ticket a una fase | `update_work_package` con `phase_id` | Disponible |
| Sacar un ticket de toda fase | `update_work_package` con `phase_id: 0` | Disponible |
| Crear, renombrar, reordenar o cerrar una fase | — | **No existe en la API** |

**Pasos manuales.** En la interfaz de ITFlow:

1. Abrir el proyecto (`Projects` → el proyecto).
2. En la seccion de fases, usar `Add phase` para crear, el lapiz para renombrar, y el
   numero de fase para reordenar.
3. Cerrar una fase marca `project_phase_completed_at`; el MCP lo lee despues, pero no lo
   escribe.
4. Volver a leer con `get_project` para obtener el nuevo `project_phase_id`, que es el
   valor que luego se pasa en `phase_id`.

**Por que no se replica aqui.** Escribir una fase exigiria tocar la base de datos de
ITFlow o automatizar su interfaz web, y ninguna de las dos es una via que este servidor
use (D-50). Una fase inventada por fuera de ITFlow tampoco pasaria su propia validacion.

---

## 2. Completar y reabrir un proyecto

**Que existe.** `projects/complete.php` y `projects/reopen.php` existen en ITFlow y
funcionan.

**Por que no se exponen.** Decision del owner (D-62, confirmada en D-67): completar y
reabrir son cierres, y los cierres los hace el owner. Un agente puede preparar el cierre
y dejarlo listo, nunca firmarlo.

**Pasos manuales.** En ITFlow, abrir el proyecto y usar `Complete` o `Reopen`. El MCP lo
vera en el siguiente `get_project`, en `project_completed_at`.

**Lo que si puede un agente.** Archivar y desarchivar (`archive_project`,
`unarchive_project`, desde 1.8), que es reversible y no cierra nada. Archivar un
proyecto **ya completado** se rechaza con `precondition_failed`, precisamente para que
archivar no sirva como forma indirecta de tocar un cierre del owner.

---

## 3. Borrar

**Que existe.** ITFlow publica endpoints de borrado para proyectos y otras entidades.

**Por que no se exponen, y no se van a exponer.** Ninguna herramienta de este servidor
borra nada, en ninguna version. El contrato de endpoints prohibidos lo comprueba en cada
ejecucion de pruebas: si alguien anadiera una ruta con `delete` en el nombre, el conjunto
de pruebas falla.

**Pasos manuales.** Solo en la interfaz de ITFlow, y solo una persona.

---

## 4. Secretos de credenciales

**Que falta.** Las lecturas y escrituras de credenciales quedan ocultas mientras el
servidor no tenga configurada la contrasena de descifrado de ITFlow.

**Consecuencia visible.** Una identidad publica **menos herramientas de las que su rol
concede**: hoy, en produccion, un orquestador tiene 29 herramientas por rol y publica 26,
y las tres que faltan son las de credenciales. No es un estrechamiento por identidad; es
que la funcion entera esta apagada.

**Pasos manuales.** Configurar la contrasena de descifrado en el servidor, con el
procedimiento de `docs/CREDENTIALS-DESIGN.md`. Mientras no este, cualquier consulta de
credenciales se responde como herramienta inexistente.

---

## 4b. Visibilidad de SLA

**Que falta.** ITFlow no publica ningun endpoint de SLA en `api/v1`. Medido el 2026-12-14: la tabla
`sla_assignments` existe y la usan `admin/sla.php` y `functions/sla.php`, pero ninguna ruta de la
API la expone. Es el mismo caso que las fases: el dato existe y no se puede leer por API.

**Lo unico que el MCP si controla.** La **prioridad** del ticket (`Low`, `Medium`, `High`,
`Urgent`), con `update_work_package`. No es un detalle cosmetico:
`api/v1/tickets/ticket_model.php:36` dice que las asignaciones de SLA se indexan por esas cuatro
cadenas exactas, asi que cambiar la prioridad **es** lo que mueve el SLA de un ticket.

**Pasos manuales.** Consultar y configurar el SLA en `Admin > SLA` en la interfaz de ITFlow. El
tiempo de primera respuesta se puede ver en el ticket (`ticket_first_response_at`), y una respuesta
**publica** lo fija si estaba vacio, de modo que responder al cliente mueve la metrica.

---

## 5. Lo que se hace en el panel, no por API

Estas no son brechas de ITFlow sino limites deliberados de este servidor (D-60):

- El panel **no crea administradores**. Darse de alta como administrador se hace con
  `admin-create` desde el servidor, con el servicio detenido.
- El panel **no reinicia el servicio**. La cuenta de servicio no tiene ese privilegio, y
  darselo convertiria un panel comprometido en ejecucion de comandos como root.
- Poner plazo a un token que no lo tiene se hace con **Rotate MCP token**, eligiendo el
  plazo. No hay forma de caducar un token vivo sin entregar uno nuevo al agente, y eso es
  a proposito.
