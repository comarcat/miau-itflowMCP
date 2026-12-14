# 1.7 — Identidad y administración · Inventario y plan

**Fecha:** 2026-12-13 · **Base:** `main` en `af406a7`, **1.6.1 instalada en producción**
**Encargo:** [ROADMAP-2.0.md](ROADMAP-2.0.md) §4 (1.7) y §6 — «audit existing identity and token
functions **first**».

Lo que sigue está medido contra el código y contra la base de producción, no contra el recuerdo.

---

## 1. Lo que ya existe, medido

### La tabla `identities`, tal como está hoy

```sql
CREATE TABLE identities (
 name TEXT PRIMARY KEY,
 role TEXT NOT NULL,
 token_sha256 TEXT NOT NULL UNIQUE,
 client_ids_json TEXT NOT NULL,
 project_ids_json TEXT,
 ticket_ids_json TEXT,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
);
```

### Las cinco identidades de producción

| Nombre | Rol | Clientes | Proyectos | Activa | Operaciones | Última actividad |
|---|---|---|---|---|---|---|
| `claude-mail` | orchestrator | `[1]` | `[2]` | sí | 88 | 2026-12-13 |
| `claude-pm` | orchestrator | `[1]` | `[]` | sí | 80 | 2026-12-14 |
| `claude-reader` | reader | `[0, 1]` | — | sí | 23 | 2026-12-13 |
| `claude-orchestrator` | orchestrator | `[1]` | `[]` | sí | 6 | 2026-12-13 |
| `codex-reader` | reader | `[0, 1]` | — | sí | 4 | 2026-12-12 |

**El nombre lleva dentro el cliente MCP** (`claude-`, `codex-`), que es exactamente lo que el
roadmap manda dejar de hacer. Y la última actividad **no está en la tabla**: la calculé con un
`max(timestamp)` sobre `audit`, que es donde vive de verdad.

### Inventario contra los entregables de 1.7

| Entregable | Estado | Evidencia o brecha |
|---|---|---|
| Registro individual de agentes | **Implementado** | `create_identity` con rol, clientes, proyectos y tickets; API y pantalla del panel desde 1.6.0 |
| Creación de tokens | **Implementado** | `secrets.token_urlsafe(32)`, solo se guarda la huella, se muestra una vez (G07) |
| Revocación de un token | **Implementado** | `revoke_identity`, auditada, con recarga en caliente (G08) |
| **Reactivar** una identidad revocada | **Falta** | Medido: el único `UPDATE identities SET enabled=` del código pone `0`. La revocación es **de ida y sin vuelta**, y la pantalla tampoco ofrece el camino |
| **Rotación del token MCP** | **Falta** | Lo que hoy se rota es la **API key de ITFlow** por identidad (`identity.api_key_rotated`). El bearer del agente **no se puede reemitir**: para cambiarlo hay que revocar y crear otra identidad, con otro nombre, y eso rompe la atribución histórica |
| **Caducidad configurable** | **Falta** | `expires_at` existe en `mcp_secrets`, **no en `identities`**. Un token de agente vive para siempre |
| Habilitar / deshabilitar | **Parcial** | La columna `enabled` existe y se respeta; solo falta el camino de vuelta, que es la fila de arriba |
| Permisos por **rol** | **Implementado** | `ROLE_RANK` y `MUTATION_MIN_ROLE` en `models.py`, fuente única para las 17 herramientas que mutan |
| Permisos por **herramienta** | **Falta** | Medido: `grep` de `tools_json`, `allowed_tools` y `tool_permission` sobre `src/` devuelve **cero**. El permiso se deduce del rol y de nada más, así que no se puede dar a un agente `log_work` sin darle todo lo de su rango |
| Alcance por cliente y proyecto | **Implementado** | `client_ids_json`, `project_ids_json`, `ticket_ids_json`, con techos de entorno por encima |
| Auditoría por agente | **Implementado** | `audit.identity` en cada fila, con herramienta, resultado, alcance y duración |
| **Última actividad** en la ficha | **Falta** | Derivable de `audit`, pero no hay columna ni la pantalla la muestra. Hoy no se ve qué identidad lleva un mes sin usarse |
| **Prueba de conexión** por identidad | **Falta** | No existe. Para saber si un token sirve hay que usarlo |
| Correlación de sesión | **Falta**, y la columna engaña | `audit.correlation_id` existe y el panel lo busca, pero `runner.py:1343` lo rellena con `op_id or uuid4().hex`: es el id de la **operación**, o uno aleatorio por llamada. **No correlaciona una sesión con nada.** Un nombre de columna que promete más de lo que hace, que es la familia de defecto más repetida de este proyecto |
| **ID de agente estable** | **Falta** | El identificador es el nombre, y el nombre nombra al cliente. Decisión del owner, abajo |
| Varios administradores | **Implementado, sin verificar** | Medido: `create_admin` solo falla por `IntegrityError`, es decir por **nombre repetido**. Nada impide un segundo `admin-create` con otro usuario. Nadie lo ha hecho: producción tiene **1** |
| Recuperación por instalador/SSH | **Parcial** | El camino existe (`admin-create`, `rotate-secret-key`), y **nunca se ha ensayado** una pérdida de acceso |
| El panel **no** crea administradores ni reinicia el servicio | **Cumplido y así se queda** | D-60. El roadmap lo ratifica para 1.7 |
| Cuentas de servicio por agente en ITFlow | **Bloqueado aguas arriba** | La API key es del usuario dueño; el nombre de la identidad MCP **no llega a ITFlow**. La atribución por agente vive solo en la auditoría del MCP, y eso hay que seguir diciéndolo en vez de disimularlo |

**Recuento: 9 implementados, 3 parciales, 8 faltantes, 1 bloqueado aguas arriba.**

---

## 2. La decisión que bloquea el resto: el ID de agente estable

El roadmap pide «a stable agent ID independent of Claude/Codex/model». Hoy el identificador es
`identities.name`, que además es clave primaria y a la que apunta
`mcp_secrets.identity_name` con `ON DELETE CASCADE`. Tres caminos:

| | Camino | A favor | En contra |
|---|---|---|---|
| **A** | **Un `agent_id` opaco e inmutable** (16 bytes hex), generado al dar de alta. El `name` pasa a ser una etiqueta que se puede cambiar | Sobrevive a renombrar, a cambiar de cliente y a rotar el token. Es lo que pide el roadmap | Migración 006 y una columna nueva en `audit`. Las filas viejas hay que rellenarlas |
| **B** | Derivar el ID de la huella del token | Sin columna nueva | **Descartado**: rotar el token cambiaría el ID, que es justo lo que un ID estable no puede hacer |
| **C** | Dejar el nombre y prohibir renombrar | Cero trabajo | Es lo de hoy, y los nombres ya llevan dentro `claude-` y `codex-`. No resuelve nada |

**Mi recomendación: A, con la migración mínima.** Añadir `agent_id TEXT NOT NULL UNIQUE` a
`identities` y rellenar las cinco existentes; añadir `agent_id` a `audit` para las filas nuevas,
dejando las históricas con su nombre y sin inventarles un ID que no tenían. **No** cambio la clave
primaria en 1.7: tocar una PK referenciada por `ON DELETE CASCADE` es el tipo de cambio que no se
hace a la vez que otras siete cosas.

---

## 3. Criterios de aceptación propuestos (I01–I12)

Para aprobar **antes** de implementar, como exige RG02.

| ID | Criterio | Cómo se mide |
|---|---|---|
| I01 | Cada identidad tiene un `agent_id` opaco e inmutable, distinto de su nombre | Migración aplicada; las cinco de producción lo tienen; renombrar no lo cambia |
| I02 | Diez agentes distintos se dan de alta con alcances diferentes | Prueba que crea 10 y comprueba los 10 alcances |
| I03 | Revocar un token **no** afecta a los demás | Los otros nueve siguen autenticando; el revocado da 401 |
| I04 | **Rotar** el token de un agente sin tocar su identidad ni su historial | El token viejo da 401, el nuevo funciona, el `agent_id` y la auditoría previa no cambian |
| I05 | Una identidad revocada se puede **reactivar** | `enabled` vuelve a 1, auditado, y el token vuelve a servir |
| I06 | Caducidad configurable por identidad | Un token vencido da 401 con razón propia, distinta de «revocado» |
| I07 | Permisos **por herramienta** por encima del rol, que solo pueden **estrechar** | Un `orchestrator` sin `log_work` recibe un rechazo auditado; ampliar por encima del rol se rechaza |
| I08 | Peticiones fuera de alcance y con token revocado fallan | Cruce de cliente y de proyecto rechazado y auditado |
| I09 | Cada operación se atribuye a la identidad autenticada | Fila de `audit` con `agent_id` y nombre |
| I10 | La ficha muestra **última actividad** y recuento por agente | Coincide con `max(timestamp)` de `audit` |
| I11 | **Prueba de conexión** por identidad, que no revela el token | Responde si el token vive, sin imprimirlo ni su longitud |
| I13 | `correlation_id` dice lo que hace, o se renombra | O correlaciona sesión de verdad, o la columna pasa a llamarse por lo que contiene |
| I12 | Recuperación de acceso administrativo **ensayada** | Segundo administrador creado por el instalador; pérdida de acceso del primero simulada y recuperada |

**Lo que 1.7 no hace, y hay que decirlo:** no habilita que el panel cree administradores ni que
reinicie el servicio (D-60), y no finge que el nombre del agente llegue a ITFlow.

---

## 4. Orden propuesto

| Orden | Trabajo | Por qué va aquí |
|---|---|---|
| 1 | ~~Migración 006: `agent_id`~~ | **Hecho** el 2026-12-13. Camino **A**, como recomendé. 8 pruebas, incluida la del relleno de las cinco identidades que ya existían. I01 |
| 2 | ~~Reactivar y rotar el token~~ | **Hecho** el 2026-12-13. API, pantalla y pruebas, incluidas las de navegador real. I04, I05 |
| 3 | Caducidad por identidad, con razón de rechazo propia | I06 |
| 4 | Permisos por herramienta, que solo estrechan | Es el cambio con más superficie de seguridad; va cuando lo anterior está fijo. I07 |
| 5 | Última actividad y prueba de conexión | I10, I11 |
| 6 | Pantalla: las acciones nuevas, y los alcances legibles | §3 del roadmap |
| 7 | Ensayo de recuperación con un segundo administrador | I12. Necesita ventana del owner |
| 8 | Diez agentes de punta a punta | I02, I03, I08, I09. Es la prueba de salida |

Los pasos 1 a 6 no necesitan nada del owner salvo la decisión del ID. El 7 sí.

---

## 4b. Paso 1, hecho

Migración **006**, por el camino A y sin tocar la clave primaria, como estaba propuesto.

| | |
|---|---|
| `identities.agent_id` | 16 bytes aleatorios en hexadecimal, generados **en la misma transacción** que la identidad, así que no puede existir una identidad sin id |
| Relleno de las existentes | `lower(hex(randomblob(16)))` por fila. Probado con las cinco nombres de producción: cinco ids distintos, ninguno vacío |
| Cómo se impide el vacío | La columna se añadió con `DEFAULT ''` porque `ALTER TABLE` no admite `NOT NULL` sin defecto; el **índice único** impide que ese `''` se repita, y hay una prueba que lo comprueba insertando dos |
| `audit.agent_id` | **Admite nulo a propósito.** Las filas anteriores a la migración no tenían id, e inventarles uno sería una mentira que la columna no podría distinguir de la verdad |
| En la auditoría nueva | Van los **dos**: el nombre, que es lo que se lee en la rejilla, y el id, que es lo que sobrevive a un renombrado |

**Un defecto que encontré al hacerlo, antes de que fuera uno.** La inserción en `audit` buscaba
la fila ya existente con `values[-1]`, asumiendo que `audit_key` era siempre el último valor.
Al añadir `agent_id` detrás, esa suposición pasaba a ser falsa y la deduplicación de auditoría
habría empezado a buscar por la columna equivocada, en silencio. Ahora busca por
`values[keys.index("audit_key")]`, que no depende del orden.

**Medido:** `pytest` **1228 aprobadas, 17 omitidas** —las mismas 17 de siempre—, `ruff` 0 y 0,
`mypy --strict` 0. Dos pruebas que fijaban el esquema en el número 5 ahora lo **derivan** del
directorio de migraciones, para que la siguiente migración no vuelva a romperlas.

**Sin instalar.** Esto no toca producción hasta que 1.7 esté completa y aprobada.

## 4c. Paso 2, hecho

| | |
|---|---|
| `reinstate_identity` | Devuelve `enabled` a 1, auditado como `identity.reinstated`, **con el mismo `agent_id`**: vuelve la misma identidad, no un parecido |
| `rotate_identity_token` | Emite un bearer nuevo y **solo** cambia `token_sha256`. Nombre, rol, alcances y `agent_id` quedan como estaban |
| Rutas | `POST /api/identities/{name}/reinstate` y `POST /api/identities/{name}/token` |
| Recarga | Las tres rutas de identidad comparten ahora un `_reload_or_503`, para que ninguna pueda informar de un éxito que el proceso vivo no recogió |
| Pantalla | Botones **Rotate MCP token** y **Reinstate**, y el `agent_id` en la rejilla, acortado y con el valor completo en el título |

**Dos secretos distintos en la misma fila, y por eso ningún botón dice solo «rotar».** Uno
reemplaza la API key de ITFlow de esa identidad; el otro, el bearer del agente. Confundirlos es
fácil y caro, así que las etiquetas lo dicen.

**Un asunto de pruebas que merece quedar escrito.** G07 comprueba que ni el token ni **su
longitud** aparezcan en la auditoría, buscando el número de dos cifras. Desde que la auditoría
lleva el `agent_id` —32 caracteres hexadecimales al azar— ese número aparece por casualidad una
vez de cada nueve. No es una fuga: el id sale de su propio `secrets.token_bytes(16)` y no puede
codificar la longitud del token. **No lo deduje, lo comprobé a la mala:** mi propia prueba pasó
aislada y falló en la corrida completa, y hubo un tercer caso igual. En los tres se excluye el id
antes de buscar, en vez de ablandar la comprobación. Una prueba que falla una vez de cada nueve es
peor que no tenerla, porque enseña a ignorarla.

**Medido, dos corridas completas seguidas:** `pytest` **1236 aprobadas, 17 omitidas** las dos
veces; `ruff` 0 y 0 sobre 102 ficheros; `mypy --strict` 0.

## 4d. Paso 3, hecho: caducidad del token (I06)

**Lo que pidió el owner, literal:** «90 dias por defecto pero el usuario puede seleccionar mas o
menos tiempo y una opcion (checkbox) de seleccionar no caducar con una advertencia de seguridad
para confirmar la accion o cancelarlo». Está implementado así y nada más.

| | |
|---|---|
| Esquema | `007_token_expiry.sql`: `identities.expires_at TEXT` e índice. **Las identidades que ya existen quedan en NULL**, es decir sin caducidad: caducar en una migración a cinco agentes en producción es dejarlos fuera sin avisar |
| Defecto | `DEFAULT_TOKEN_DAYS = 90` en `config.py`, aplicado **al alta**, no en el esquema |
| Plazo elegido | `expires_in_days`, de 1 a `MAX_TOKEN_DAYS = 3650`. Más de diez años es un dedazo, no una intención |
| Sin caducidad | Solo con `never_expires: true`. Ni un campo vacío, ni un cero, ni un `null` valen: eso es lo que manda un formulario roto |
| Advertencia | El checkbox abre un `confirm()` que dice qué implica y se puede **cancelar**; si se cancela, no se crea nada |
| Rotación | `rotate_identity_token` **reinicia el reloj**. Un secreto nuevo con el plazo viejo es media rotación |
| Pantalla | Campo «Token expires in (days)» con 90 puesto, checkbox, y columna **Token expires** con la fecha y los días que quedan, o «Never» |
| Enforcement | `identity_has_expired()` en `identity.py`, aplicado en `TokenAuthenticator.authenticate` y en el `current` de los dos proveedores |

**El motivo de rechazo es propio: «Authentication has expired.», no «is invalid.».** Es una
enumeración mínima a cambio de que un agente pueda distinguir «rota tu token» de «tu token está
mal». ERR-063 y ERR-064 costaron un día cada uno justamente porque el mensaje culpaba a lo que no
era.

**Una fecha ilegible cuenta como caducada.** Fallar cerrado: un plazo que nadie puede interpretar
no es permiso para seguir trabajando.

**Un error que cometí y conviene que quede:** la edición que añadía `expires_at` a la auditoría
cayó en `reinstate_identity` en vez de en `rotate_identity_token`, porque las dos funciones tenían
el mismo trozo de JSON. Habría sido un `NameError` en la primera reinstalación. Lo vi al releer la
numeración de líneas, no por una prueba.

**La comprobación de longitud del token, ahora estructural.** En el paso 2 excluí el `agent_id`
antes de buscar el número de dos cifras. Con la caducidad el detalle de auditoría lleva además una
marca ISO, y una marca ISO contiene cualquier pareja de dígitos cada vez que coinciden los
segundos: la misma prueba volvió a fallar, esta vez por el reloj. **Parchear la exclusión una
tercera vez era tratar el síntoma.** Las tres comprobaciones pasan ahora a exigir que las claves
del detalle sean exactamente las esperadas y a buscar la longitud solo en lo que queda al quitar el
id y la fecha. Es más fuerte que antes, no más blanda: lo que de verdad descarta una fuga es que no
haya ningún campo de más.

**Medido, dos corridas completas seguidas:** `pytest` **1258 aprobadas, 17 omitidas** las dos veces, incluidas las 9 en navegador real; `ruff check` 0 y `ruff format` sin cambios sobre 103 ficheros; `mypy --strict` 0.

**El arnés de DOM falso volvió a quedarse corto, y era previsible:** al añadir dos campos al
formulario, el alta reventaba al leer un campo que el arnés no tenía. Lo arreglé añadiéndolos, pero
queda dicho otra vez que ese arnés solo comprueba lo que alguien se acuerda de declararle.

## 4e. Paso 4, hecho: permisos por herramienta (I07)

Hasta 1.7 el permiso salía del rol y de nada más: dos agentes con el mismo rol podían llamar
exactamente a las mismas herramientas, así que «este orquestador crea tickets pero no resuelve
ninguno» no se podía escribir sin inventar un rol.

| | |
|---|---|
| Esquema | `008_tool_permissions.sql`: `allowed_tools_json` y `denied_tools_json`, las dos NULL para todo lo que ya existe |
| Modelo | `Identity.allowed_tools` (None = lo que dé el rol) y `Identity.denied_tools` |
| Resolución | `tools_for_identity()`: **parte del rol**, interseca con la lista permitida, resta la denegada. Ese orden es el argumento entero |
| Política | `authorize_tool` usa `identity_allows`, no `role_allows` |
| Validación | Un nombre de herramienta desconocido **es un error de configuración y se nombra**. Un typo que se ignora deja de denegar y parece que funciona |
| Pantalla | Dos campos en el alta y una columna **Tools** que dice «role default», «only …» o «never …» |

**Ampliar es imposible por construcción, no por validación.** La lista de la identidad nunca es el
punto de partida: se parte del conjunto del rol y los dos pasos siguientes solo pueden quitar. Un
lector que se liste las 29 herramientas sigue siendo un lector, porque el paso 1 nunca metió las de
escritura en el conjunto. Lo compruebo de forma exhaustiva —cada rol contra cada herramienta— en
`tests/policy/test_tool_permissions.py`, en vez de con un caso de ejemplo.

**Una denegación gana siempre**, también sobre la lista permitida de la propia identidad. La D-62
del owner tiene exactamente esta forma: un orquestador que no debe cerrar nada es un orquestador
con `resolve_work_package` y `complete_task` denegados, no un rol nuevo.

**El mensaje de rechazo no cambia.** Rol, lista, denegación y modo solo-lectura devuelven la misma
frase, así que nadie puede deducir la política probando herramientas. Hay una prueba dedicada a que
las tres rutas den literalmente el mismo texto.

**Un fallo mío que atrapó su propia prueba:** escribí `None if denied_tools else json.dumps(...)`,
invertido, de modo que **toda denegación se guardaba como NULL**. Pasaba la política, pasaba el
panel, y la regla no existía en la base. Lo cazó la prueba de extremo a extremo al releer la fila,
que es justo para lo que está.

## 4f. Paso 5, hecho: última actividad y prueba de conexión (I10, I11)

El panel sabía que una identidad existía, pero no si estaba viva. Con diez agentes, el que dejó de
funcionar la semana pasada y el que no se usó nunca se veían igual.

| | |
|---|---|
| I10 | Columna **Last activity**: fecha del último `audit`, número de operaciones y cuántas fueron denegadas |
| Fuente | `max(timestamp)`, `count(*)` y la suma de `outcome='denied'` **sobre la propia tabla de auditoría** |
| I11 | Botón **Test connection** y `POST /api/identities/{name}/test` |
| Qué responde | Una palabra de un vocabulario fijo —`ok`, `unauthorized`, `unreachable`, `error`—, el código HTTP si lo hubo, y los milisegundos |
| Qué no responde | Ni la clave, ni su longitud, ni **nada de texto que haya dicho ITFlow**: un cuerpo de error es contenido de ITFlow y la D-41 lo deja fuera del panel |

**El recuento se calcula de la auditoría, no de un contador.** Un contador es un segundo número que
puede discrepar del registro que importa; aquí no hay nada que mantener en sincronía. La prueba
compara el valor mostrado con `max(timestamp)` directamente.

**La prueba de conexión corre con la credencial de esa identidad, no con la del panel.** Para eso
`RuntimeSnapshot` expone `api_for_identity`, que entrega el cliente de un nombre sin enlazarlo como
identidad activa: fingir una sesión habría hecho que la prueba corriera como otro y no demostrara
nada. Si lo que hay es un `SettingsSnapshot` y no un runtime vivo, responde 503 en vez de fingir que
probó algo.

**Una identidad desconocida y una revocada dan el mismo 404**, a propósito.

**Una prueba mía esperaba 403 donde el panel contesta 401.** No es un defecto del panel: contesta lo
mismo a toda petición rechazada para que nadie distinga «falta sesión» de «falta CSRF». Corregí la
prueba, no el panel.

**Un fallo intermitente observado, sin cerrar:** en una de cuatro corridas, la prueba de la cookie en
navegador real falló con `CancelledError` durante el desmontaje del servidor. Tres corridas seguidas
después dieron 10 de 10. Queda anotado y vigilado en las rondas siguientes en vez de darlo por bueno.

## 4g. Paso 6, hecho: editar alcances y listas sin perder la identidad

Cambiar un alcance exigía revocar al agente y darlo de alta otra vez, lo que le cambiaba el
`agent_id` y por tanto cortaba el hilo de su historial, por un número mal escrito en una lista.

| | |
|---|---|
| Ruta | `PATCH /api/identities/{name}` |
| Qué cambia | Rol, `client_ids`, `project_ids`, `ticket_ids`, `allowed_tools`, `denied_tools` |
| Qué **no** toca | El token, su caducidad y el `agent_id`. Cambiar un alcance no debe entregar una credencial nueva ni romper el historial |
| Validación | El **mismo** `validate_identity_mapping` que usa el cargador de ficheros, con un hash de token de relleno |
| Auditoría | `identity.updated` con el **antes y el después** completos: «quién amplió el alcance de este agente y cuándo» es la pregunta que alguien hará |
| Pantalla | Botón **Edit scopes** por fila; el mismo formulario pasa a modo edición, con el nombre bloqueado, el botón cambiado y los campos de caducidad ocultos |

**Un solo formulario para alta y edición.** Dos formularios con los mismos campos acaban
divergiendo, y obligaban a reescribir un alcance entero para cambiarle un número.

**Estrechar es reversible.** Una lista se puede volver a vaciar; si no, el panel sería una trampa de
un solo sentido. Hay prueba de ello.

**Por qué la validación tiene que ser la del cargador, y no una propia:** mi primera prueba editó un
`executor` sin alcance y recibió 400. No era un fallo del panel: el cargador exige desde siempre que
un `executor` nombre proyectos o tickets, así que un panel con validación propia habría guardado una
configuración desde la que el servicio no arranca. Convertí ese hallazgo en una prueba dedicada en
vez de rodearlo.

## 4h. Paso 8, hecho: diez agentes a la vez (I02, I03, I08, I09)

El roadmap pide diez agentes porque es donde se caen las suposiciones que aguantan con uno. **Lo
primero que encontró fue un defecto grave:** ERR-066. La migración 006 puso `DEFAULT ''` y un índice
UNIQUE en `agent_id`, pero `import_legacy` no escribía la columna, así que la **segunda** identidad
de cualquier importación nueva chocaba. Producción no lo vio —su importación es anterior a 006— pero
**una instalación nueva, y sobre todo una reconstrucción desde cero tras un desastre, se quedaba en
el segundo agente**: justo el camino de recuperación, que ya es el mayor riesgo abierto. Con una
sola identidad el defecto es invisible, y por eso ninguna prueba anterior lo vio.

| Criterio | Cómo queda medido |
|---|---|
| I02 | Diez identidades con formas distintas —los cuatro roles, clientes, proyectos, tickets, lista vacía y sin lista— importadas y releídas **exactamente** como se escribieron |
| I03 | Revocada una, las otras nueve siguen autenticando con su propio token y la revocada ya no |
| I08 | Para cada una de las diez: un cliente ajeno se rechaza, y un proyecto que no nombra también |
| I09 | Una fila de auditoría por llamada, con el nombre **y** el `agent_id` correcto, diez identificadores distintos |

**`None` y `[]` siguen siendo cosas distintas** después del viaje por SQLite, que es lo que la
ERR-058 dejó dicho: la lista vacía es «no reclamo proyecto propio» y la ausencia es «sin
restricción». La prueba lo comprueba campo a campo, no por encima.

## 4i. I13, resuelto: `correlation_id` dice lo que contiene

Guardaba `op_id or uuid4()`. Para una escritura eso **sí** correlaciona —todos los intentos y la
reproducción idempotente de una misma operación comparten el id— pero para **toda lectura** era un
valor aleatorio nuevo que no enlazaba con nada: un campo con forma de enlace que no enlazaba.

Ahora guarda el `operation_id` y nada más: NULL en una lectura, porque una lectura no pertenece a
ninguna operación. El nombre pasa a ser cierto sin tocar el esquema.

**Por qué no lo renombré, que era la otra opción del roadmap.** Renombrar la columna exige una
migración que una versión anterior no sabe leer, y el rollback entre 1.5 y posteriores es una red
que hoy funciona —medido el 2026-12-13—. Romper la rejilla de auditoría de 1.6.1 para mejorar una
etiqueta es mal cambio. **Correlacionar una sesión entera de agente** es otra función, más grande, y
necesita decisión del owner: queda apuntada para 2.0, no hecha a escondidas.

## 5. Lo que necesito del owner para empezar

| | Pregunta | Bloquea |
|---|---|---|
| 1 | ¿Camino **A** para el ID de agente estable? | el paso 1, y con él todo lo demás |
| 2 | ¿Cuántos administradores del panel, y quién es el segundo? | el paso 7 |
| 3 | ¿Qué caducidad por defecto para un token de agente —90 días, un año, sin caducidad salvo que se pida? | el paso 3 |
| 4 | S-24: ¿se retira la raíz Origin del almacén del sistema? | nada de 1.7; sigue pendiente de 1.6.x |
