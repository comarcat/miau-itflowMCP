# Plan 1.12 — Operación empresarial

Fecha: **2026-12-14**. Autor: arquitecto. Estado: **cuatro entregables hechos, tres
esperando al owner.**

1.12 es la versión de «operar esto como una empresa». El roadmap pide nueve cosas y
**cuatro no necesitan ninguna decisión suya**: registro estructurado, métricas,
exportación de auditoría y paquete de diagnóstico. Esas cuatro están construidas y
medidas, y son lo que documenta este plan. Las otras —ensayo de restauración, Docker como
despliegue primario y asistente de configuración— se quedan donde estaban, y la primera
sigue siendo **el mayor riesgo abierto del proyecto**.

---

## 1. El inventario, medido contra el código

| Entregable | Antes de 1.12 | Después |
|---|---|---|
| Registro estructurado | `logging` con mensajes deliberadamente pobres: se veía que algo se rechazó, no qué | Una línea JSON por llamada, con **lista blanca de campos** |
| Métricas | No existían | `GET /api/metrics`, derivadas de la auditoría |
| Exportación de auditoría | El panel la mostraba y la paginaba; no se podía llevar | CSV y JSON lines, con la descarga auditada |
| Paquete de diagnóstico | No existía | `GET /api/diagnostics` y `miautrix-itflow-mcp diagnostics` |
| Comprobaciones de salud | `itflow_health`, `status`, `check-isolation.py`, capacidades | Sin cambios |
| Retención | 30 días de resultados, 400 de auditoría | Sin cambios |
| **Restauración ensayada** | **Nunca se ha hecho** | **Sigue sin hacerse: necesita una ventana suya** |
| Docker como despliegue primario | No existe | **Decisión suya** |
| Asistente de configuración | No existe | No construido: va detrás de la decisión de Docker, porque un asistente que configura el despliegue equivocado es trabajo tirado |

---

## 2. Registro estructurado

**El problema real no era el formato.** Hasta 1.11 los mensajes eran pobres a propósito:
cualquier mensaje más rico arriesgaba llevar texto de ITFlow o un token a un archivo que
nadie trata como sensible. Esa decisión compró seguridad y la pagó con ceguera. La salida
no es escribir mensajes más ricos, es **estructura con vocabulario cerrado**.

| Decisión | Por qué |
|---|---|
| `LOG_FIELDS` es la lista blanca, y **descarta** en vez de recortar | Recortar deja un prefijo y un marcador le dice al lector que hay algo que ir a buscar. Un campo que nadie listó no llega, sea del tipo que sea y se pase como se pase |
| Un valor que no es escalar **tampoco pasa**, aunque su clave esté permitida | Un diccionario bajo una clave permitida serializaría lo que lleve dentro, que es justo la fuga que la lista evita |
| Los hechos salen del **mismo diccionario que escribe la fila de auditoría** | Un registro que se llena por un camino y una auditoría que se llena por otro se separan, y entonces el operador tiene dos números y ninguna verdad. Aquí no pueden discrepar: hay una sola fuente |
| El formato se elige de `MCP_LOG_FORMAT`, **leído del entorno antes que nada** | La configuración vive en SQLite desde 1.5 y puede no cargar. El momento en que la configuración falla es exactamente cuando hace falta el registro |
| Un valor desconocido **no impide arrancar**: cae a `text` | El registro es lo que explica por qué un arranque falló; una errata ahí no puede quitarle eso al operador. La errata se sigue denunciando, pero la denuncia el validador de configuración |
| Una excepción se reporta **por tipo**, nunca con traza | Una traza puede citar una línea de datos que vino de ITFlow |
| La línea por llamada se emite **solo en modo `json`** | En texto no hay formateador que pinte los campos, así que la línea leería `INFO:…:tool.call` y no diría nada mientras llena `journalctl`: ruido sin información, y un cambio de volumen que nadie pidió en un servidor que se actualiza. En texto el servidor registra exactamente lo que registraba 1.11 |
| Lo anterior es un **nivel** en un logger propio, no una bandera | Un nivel es lo que `logging` ya entiende, y deja pasar un `ERROR` en los dos modos. Por eso `audit.persist_failed` es fiable: es el único rastro que queda cuando lo que falla es la tabla de auditoría, y no puede depender de una elección de formato |
| `configure_logging` reemplaza **solo su propio manejador** | Quitar todos parecía más limpio y era un defecto (ERR-068): el logger raíz es compartido, y arrancar manejadores ajenos rompe a quien use esta biblioteca. En producción habría desactivado en silencio cualquier manejador que el operador añadiera |

Ausentes de la lista blanca a propósito, y el motivo: `payload` y `result` (son contenido
de ITFlow o del agente), `token`, `api_key` y `password` (D-41 y la regla de ERR-048),
`error_message` (un mensaje del servidor remoto puede devolver citado un ticket) e
`intent` (el agente lo escribe para el panel, no para un recolector de logs).

Dónde se emite: en `_audit_later` **antes** de intentar escribir la fila, y en
`_finish_reserved_audit`. Emitir antes es deliberado: cuando lo que falla es la tabla de
auditoría, la línea de registro es el único rastro que queda, y por eso el fallo de
persistencia emite además `audit.persist_failed` con las mismas coordenadas.

## 3. Métricas

**Derivadas, no contadas.** El diseño obvio es un contador en memoria por herramienta. Es
también el que sale mal: vive en un proceso, se pone a cero al reiniciar, y puede
discrepar de la fila de auditoría de la misma llamada. La tabla `audit` ya guarda cada
llamada con su resultado y su duración, así que una métrica es **una pregunta hecha al
registro**, que no puede separarse de él. El precio es que las métricas duran exactamente
lo que la retención de auditoría —400 días— y ni un día más; es la respuesta honesta en
lugar de la cómoda.

**Percentil, no media.** El p95 se calcula con una función de ventana sobre las duraciones
reales. Una media esconde justo la cola que el operador busca: diez lecturas rápidas y una
escritura de doce segundos promedian algo que parece sano.

Qué responde: totales de la ventana, desglose por resultado, por herramienta (llamadas,
fallos, p95 y máximo), por agente (con la última actividad), por código de error, más las
operaciones abiertas y las reclamaciones vivas. Solo recuentos y milisegundos.

## 4. Exportación de auditoría

El panel ya enseñaba y paginaba la auditoría; lo que no podía era entregarla. Una
exportación es cómo una auditoría **sobrevive a este servidor**: la barrida de retención a
los 400 días deja de ser una pérdida si alguien se llevó una copia.

| Decisión | Por qué |
|---|---|
| Lleva **exactamente las columnas de la rejilla**: identificadores, resultado, código de error, duración | — |
| **No** lleva `detail_json` de la tabla administrativa | Es texto libre que escribió un administrador, y es el único sitio donde una mano descuidada pudo poner algo que proteger. La rejilla lo enseña en pantalla a un administrador con sesión, que es un público más estrecho que un archivo que circula por correo |
| La descarga **se audita**, con el número de filas | Llevarse una copia de la auditoría es justo el tipo de acto que la auditoría existe para registrar |
| `limit` acotado a 50 000 y respuesta construida en memoria | El tope es real y no un consejo |

## 5. Paquete de diagnóstico

Existe para que **alguien que no es el owner** pueda diagnosticar este servidor sin que le
manden capturas. Eso solo es seguro si el paquete no puede llevar un secreto, así que está
construido como una **proyección explícita**: cada campo está nombrado en
`observability.diagnostic_bundle`, y un ajuste que guarda un secreto se reporta como
`..._configured: true|false`, nunca como valor, prefijo ni longitud.

**No es un recorrido sobre `Settings`.** Recorrer la dataclass significaría que el próximo
campo que alguien añada aparece en el paquete por omisión, y el próximo campo puede ser un
secreto. Nombrar los campos significa que uno nuevo está ausente hasta que alguien decide
que pertenece.

Dos caminos, el mismo contenido:

- `GET /api/diagnostics` en el panel, y `?download=1` para bajarlo como archivo.
- `miautrix-itflow-mcp diagnostics` en la consola, que **no necesita panel, ni oyente HTTP,
  ni cuenta de administrador**. Los momentos en que alguien quiere un paquete se solapan
  mucho con los momentos en que el panel no se puede alcanzar.

La base se abre `mode=ro`: producir un diagnóstico nunca puede ser lo que cambie el estado
de un servidor por el que alguien ya está preocupado. Y si la base es justo lo que está
roto, el paquete **se construye igual** con esos campos en `null`, porque un diagnóstico
que se niega a correr porque lo que iba a diagnosticar está roto no es un diagnóstico.

---

## 6. Lo medido

| | |
|---|---|
| Pruebas nuevas | 29 en `tests/observability/` y 15 en `tests/panel/test_observability.py` |
| Defectos propios encontrados y corregidos | 1 (**ERR-068**), encontrado por la pasada completa y no en aislamiento |
| Comprobaciones del arnés de DOM | 11 nuevas sobre las dos vistas |
| Herramientas MCP | **41, sin cambios**: nada de 1.12 es una herramienta de agente, y eso es correcto. Métricas, exportación y diagnóstico son del operador, no del agente |
| Migraciones | **Ninguna**: todo sale de tablas que ya existen |
| Pasada completa tras construirlo | **1.471 pasadas, 17 omitidas** en 370,86 s; `ruff check`, `ruff format --check` y `mypy --strict` limpios sobre 30 ficheros de `src/`; `node --check` y el arnés de DOM, limpios |

---

## 7. Lo que necesito del owner

1. **Ventana para el ensayo de restauración.** Es el mayor riesgo abierto del proyecto y
   el criterio de salida de 1.12. Desde 1.6 el proyecto anota que nadie ha ejercitado la
   recuperación desde snapshot con reconciliación de escrituras remotas posteriores.
   Mientras no se haga, «un administrador independiente puede recuperar» es una afirmación
   sin medir.
2. **¿Docker pasa a ser el despliegue primario?** Implica mantener dos formas de instalar
   durante un tiempo.
3. El asistente de configuración va detrás de la 2: configurar el despliegue equivocado es
   trabajo tirado.

---

## 8. Lo que 1.12 deliberadamente no hace

- **No envía los registros a ninguna parte.** No hay exportador a Prometheus ni a un
  recolector. Emitir JSON a `stderr` es lo que permite que `journalctl` y cualquier
  recolector lo recojan sin que este servidor abra una conexión de salida más.
- **No muestrea ni agrega en memoria.** Ver la sección 3.
- **No correlaciona una sesión entera de agente.** `audit_key` y `correlation_id` enlazan
  los intentos de **una operación**, no la sesión; correlacionar la sesión es una función
  distinta y más grande, y necesita una decisión del owner (ver la nota de
  `correlation_id` en `runner.py`).
- **No añade ninguna herramienta MCP.** Un agente no necesita leer las métricas de su
  propio servidor, y dárselas sería ampliar su alcance sin que nadie lo pidiera.
