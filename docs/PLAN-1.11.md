# Plan 1.11 — Colaboración entre agentes

Versión del roadmap de producto 2.0, sección 1.11. Fecha: **2026-12-14**. Autor: arquitecto.

Es la única versión del camino a 2.0 que **no depende de ninguna decisión del owner**, y la que él
más usa de hecho: ya corre varios agentes a la vez. Por eso se construyó antes que 1.10 y 1.12.

---

## 1. El problema, dicho con precisión

El roadmap avisa de una confusión que había que evitar, y es la frase que gobierna todo este plan:

> Lo que hay hoy (`reserve` en el runner) impide que la **misma** operación se ejecute dos veces; no
> impide que dos agentes hagan **lo mismo** con claves distintas.

Son dos mecanismos distintos y no se pueden mezclar:

| | Idempotencia técnica (desde 1.0) | Reclamación de trabajo (1.11) |
|---|---|---|
| Qué impide | Que un mismo `operation_id` escriba dos veces | Que dos agentes trabajen el mismo ticket |
| Dónde vive | Tabla `operations`, por identidad y operación | Tabla `work_claims`, por ticket |
| Qué pasa al repetir | Se devuelve el resultado guardado | Se extiende la reclamación propia |
| Caduca | No; se conserva y se concilia | **Sí**, de 1 a 1440 minutos |

Un agente que cae no deja un ticket bloqueado para siempre: la reclamación caduca sola. Esa es la
razón de que exista un plazo y no un candado.

---

## 2. Dónde vive una reclamación

**No en ITFlow.** No hay campo donde ponerla sin inventar un uso nuevo de `ticket_assigned_to`, que
significa otra cosa y lo usan personas. Va en la base local, con caducidad y con el agente dueño.

Eso hay que decirlo en voz alta, y está escrito en la descripción de la propia herramienta: **una
persona trabajando en la interfaz de ITFlow no verá la reclamación**. Es el precio de no escribir
bookkeeping de máquinas en un campo que lee un humano.

### 2a. Un concepto nuevo en el modelo: `LOCAL_WRITES`

Hasta 1.11 todo era `MUTATIONS` (escribe en ITFlow) o lectura. Una reclamación no es ninguna de las
dos, y forzarla a una de las dos habría roto algo:

- **No es una mutación.** No lleva `operation_id`, y `tools/__init__.py` ahora *rechaza* una
  herramienta local que lo declare. Una mutación necesita clave porque un POST que quizá llegó hay
  que conciliarlo; una reclamación es una transacción `BEGIN IMMEDIATE` en SQLite: repetirla da la
  misma respuesta y no hay nada que conciliar.
- **No es una lectura.** `MCP_READ_ONLY` la bloquea igual que a una mutación. Quien pide un servidor
  de solo lectura pide uno inerte.

De ahí `READ_TOOLS = frozenset(ToolName) - MUTATIONS - LOCAL_WRITES`, y la prueba que exige que los
tres conjuntos sean disjuntos y cubran todas las herramientas.

---

## 3. Lo que se construyó

| Entregable | Estado |
|---|---|
| `claim_work_package` — reclamar, con plazo e intención declarada | **Hecho** |
| `release_work_package` — soltar; solo el dueño, salvo `force` del owner | **Hecho** |
| `handover_work_package` — traspasar, dejando constancia de quién venía | **Hecho** |
| `list_work_claims` — quién tiene qué, dentro del alcance de quien pregunta | **Hecho** |
| Caducidad y recuperación tras caída del agente | **Hecho**: una reclamación caducada se puede retomar sin intervención |
| Evitar reclamaciones en conflicto | **Hecho**: una sola transacción serializada; el segundo agente recibe `conflict` |
| Panel: reclamaciones y operaciones pendientes | **Hecho**: `GET /api/coordination` y la sección «Agent coordination» |

Migración `009_work_claims.sql`; herramientas en `src/miautrix_itflow_mcp/tools/collaboration.py`;
almacén en `storage/database.py`. Total: **41 herramientas**, 19 mutaciones, 3 escrituras locales.

### 3a. Decisiones que tomé dentro del plan, y por qué

1. **El alcance se comprueba *antes* de escribir, dentro de la llamada**, no solo después en el
   runner. En una lectura da igual si el filtro corre después de traer la fila, porque nada cambió;
   en una reclamación no da igual, porque una reclamación guardada y luego ocultada sigue guardada.
   El runner vuelve a comprobarla a la salida: eso es una red, no un duplicado.
2. **El ticket se lee de ITFlow para obtener el alcance.** Una reclamación no puede inventarse un
   cliente. Como efecto secundario, un ticket que no existe y uno fuera de alcance fallan igual,
   que es lo que hace el resto del servidor.
3. **Reclamar dos veces extiende, no falla.** Reintentar tras un corte de red es inofensivo.
4. **`force` es solo del rol owner.** Borrar la reclamación de otro es para limpiar lo que dejó un
   agente que no va a volver, no una herramienta de trabajo diario.
5. **El traspaso empieza plazo nuevo** y conserva la intención si quien traspasa no escribe otra:
   el agente que recibe empieza ahora, y necesita saber qué era el trabajo.
6. **Una reclamación con fecha ilegible cuenta como caducada.** Una fila que nadie puede interpretar
   no puede retener un ticket para siempre.
7. **El listado filtra las caducadas en vez de borrarlas**, porque borrar en una lectura convertiría
   una lectura en escritura. Se limpian al reclamar de nuevo.
8. **El panel sí enseña las caducadas, marcadas.** Las herramientas las ocultan porque no retienen
   nada; un operador quiere ver justo lo que un agente abandonó.

---

## 4. Lo que el panel enseña ahora

`GET /api/coordination`, una sola lectura de la base local, sin tocar ITFlow —responde incluso con
ITFlow caído, que es exactamente cuando un operador mira:

- **Reclamaciones**: ticket, quién la tiene, su `agent_id`, cliente y proyecto, cuándo la tomó,
  cuándo caduca, si ya caducó, la intención y de quién venía si fue un traspaso.
- **Operaciones abiertas**: las que están en `pending` (un POST puede ir en vuelo) o en `unknown`
  (se envió y se perdió la respuesta, así que espera conciliación con la misma clave).

D-41 sigue en pie: de una operación se ve la contabilidad, nunca el `payload`, el resultado ni texto
alguno de ITFlow. De una reclamación sí se ve la intención, porque la escribió un agente para este
lector.

---

## 5. Criterio de salida

| Comprobación | Resultado |
|---|---|
| Suite completa | **1.426 pasan**, 17 omitidas (solo POSIX/Windows), en 5 min 59 s |
| `ruff check`, `ruff format --check`, `mypy --strict` | Limpios |
| `node --check panel.js` + arnés de interfaz | Limpios |
| Pruebas nuevas | 21 en `tests/collaboration/test_work_claims.py`, 8 en `tests/panel/test_coordination.py` |
| Ninguna reclamación escribe en ITFlow | Probado midiendo los POST antes y después |
| Instalación en producción | **No**: 1.8.0 sigue esperando la aprobación del owner, y 1.11 va detrás |

---

## 6. Lo que esta versión **no** hace

- No hace visible la reclamación dentro de ITFlow (sección 2).
- No reparte trabajo: decide quién lo tiene, no quién debería tenerlo.
- No vigila al agente que reclama. Si no suelta y no caduca, nadie le quita el ticket hasta que
  caduque o el owner lo fuerce.
- No hay notificación: el segundo agente se entera cuando pregunta, no cuando el primero reclama.
