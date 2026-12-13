# Definición del panel de administración — versión 1.5

Estado: **definición completa y aprobada, sin construir**. Fecha: 2026-12-12.
Decidida por el owner en dos rondas; redactada por el arquitecto. Nada de este documento está
implementado: ni una línea.

Este documento define *qué* se construye y *por qué*, con el detalle suficiente para que una
revisión independiente pueda rechazarlo antes de escribir código. No es un plan de tareas.

---

## 1. Por qué existe

Hoy administrar el MCP es editar un TOML por SSH y reiniciar un servicio. Eso funciona para dos
identidades de lectura. No funciona para lo que viene: identidades por proyecto, tokens que rotan,
alcances que cambian, y operaciones en estado `unknown` que alguien tiene que conciliar a mano
mirando la base de auditoría.

El panel resuelve cuatro cosas que hoy solo se hacen con una sesión de SSH:

1. **Ver** qué ha hecho cada agente: auditoría, operaciones, salud, alcance efectivo.
2. **Administrar identidades MCP**: crear, acotar y revocar, con su token.
3. **Administrar usuarios del panel**: verlos, cambiar su correo, restablecer su contraseña.
4. **Configurar**: el modo de escritura, las allowlists, las redes desde las que se admite
   conexión, y la conexión con ITFlow, su API key incluida.

## 2. Lo que el owner decidió

| Eje | Decisión |
|---|---|
| Alcance | **Administración completa**, incluido conmutar el modo de escritura y las allowlists |
| Exposición | **Raíz del mismo hostname**: panel en `https://mcp-flow.miautrix.tech/`, MCP intacto en `/mcp` |
| Autenticación | **Formulario con sesión**: contraseña hasheada, cookie firmada, expiración, cierre de sesión y bloqueo por intentos |
| Multiusuario | **Sí, pero solo administradores del panel.** Un menú para verlos, restablecer contraseñas, correos y keys. No hay roles de administración: todos pueden lo mismo |
| `admin_audit` | **En la misma base** que la auditoría del MCP |
| Contenido de ITFlow | **No se muestra.** El panel no abre tickets, proyectos ni documentos |
| Configuración de ITFlow | **Editable entera desde el panel**: API key, dirección web y Host |
| Almacenamiento | **Migración de TOML a SQLite, siempre.** Identidades, tokens, usuarios y configuración pasan a la base |
| Secretos en reposo | Cifrados con una clave en el entorno |
| Rollback de 1.5 | **No existe.** La migración es solo hacia delante; si algo falla, se emiten tokens nuevos |
| Numeración | 1.5 para el panel. 1.1 para lo siguiente de producto; **1.2, 1.3 y 1.4 probablemente no existirán**, porque lo que está saliendo son correcciones y esas van en 1.0.x |

### Dos cosas que cambiaron respecto de la primera redacción

**D-30 queda sustituida.** La primera versión de este documento defendía mantener las identidades en
`identities.toml`, porque el instalador respalda la base automáticamente antes de cada `upgrade` y
un `rollback` revivirá tokens revocados. El owner resolvió el conflicto por otro lado, y es una
salida válida: **1.5 no tiene rollback**. La migración va hacia delante y, si algo falla, se emiten
tokens nuevos. Sus palabras: «no es una herramienta pública aún o de gran uso». Eso es cierto hoy, y
la sección 3 dice qué hacer cuando deje de serlo.

**D-33 queda enmendada.** El cifrado en reposo que pide el owner necesita un cifrado autenticado, y
la biblioteca estándar de Python no trae ninguno. `cryptography` ya está en el árbol de dependencias
de forma transitiva, pero **habrá que declararla como dependencia directa**, porque depender por
accidente de lo que arrastra otro paquete no es depender. Es el costo honesto de esta decisión: pasa
de «ninguna dependencia nueva» a «una, auditada, estándar y ya presente».

## 3. Los riesgos que el owner aceptó, dichos una sola vez

Tres, y los tres por decisión informada. Van juntos aquí para que no haya que buscarlos.

**Primero: el panel puede habilitar escritura en producción, está en internet y tiene un solo
factor.** Un intruso que entre no solo lee: habilita escritura y se acuña un token de rol `owner`.
Y como Cloudflare termina el TLS, ve la contraseña del panel en claro (S-16). El contrapeso está en
la sección 6: techos que el panel no puede levantar.

**Segundo: revocar deja de ser definitivo si alguna vez se restaura un respaldo.** Con las
identidades en la base, el respaldo automático del instalador las lleva dentro. El cifrado **no**
protege de esto: el respaldo trae las huellas cifradas y la misma clave las descifra. La salida del
owner es que 1.5 no tiene rollback. Para que eso sea verdad y no una intención, la sección 8 exige
que el instalador **se niegue** a volver de 1.5 a 1.0.x, en vez de permitirlo y dejar una base
inconsistente. Esta decisión **debe revisarse** cuando el MCP deje de ser una herramienta de un solo
owner: en cuanto haya terceros con tokens, una resurrección silenciosa deja de ser un inconveniente.

**Tercero: el panel puede reapuntar el MCP a otro ITFlow.** Si un intruso cambia la dirección a un
servidor suyo, la API key de ITFlow viaja a ese servidor en la primera llamada. El owner eligió
«todo desde el panel» a sabiendas. La mitigación de la sección 11 no le quita nada y reduce mucho el
daño: **cambiar la dirección obliga a reintroducir la API key**, así que quien solo tenga acceso al
panel no puede usar el reapuntado para extraer la key guardada.

## 4. Qué NO hace, a propósito

- **No muestra contenido de ITFlow.** Decisión explícita del owner. Ni tickets, ni proyectos, ni
  documentos, ni el texto de las operaciones registradas. El panel administra el MCP, no es un
  visor de ITFlow. Esto también elimina de golpe toda una clase de riesgo: no hay texto de clientes
  que renderizar en un panel expuesto a internet.
- **No edita datos de ITFlow.** Para escribir están las herramientas MCP, con idempotencia,
  relectura de verificación y auditoría.
- **No aprueba gates humanos.** Es la regla más antigua del proyecto y el panel no la toca.
- **No manda correo.** El campo de correo de un usuario es una etiqueta de contacto, no un canal:
  restablecer una contraseña es que otro administrador ponga una nueva en el sitio. Añadir SMTP
  significaría una dependencia nueva, credenciales de correo en el mismo host y una vía de salida
  desde un panel que ya puede habilitar escritura. Si el owner quiere recuperación por correo, es
  una decisión aparte.
- **No tiene roles de administración.** Todos los administradores pueden lo mismo. `admin_audit`
  dice quién hizo qué, que es lo que el owner pidió.
- **No reinicia la unidad de systemd.** Ver sección 8.

## 5. Dónde viven las cosas

El owner preguntó si las keys se guardan en SQLite. En 1.0.x **no**: solo huellas, en un TOML. En
1.5 **sí**, y así queda:

| Almacén | Qué guarda | Cifrado |
|---|---|---|
| `auth` (tablas nuevas en la base del MCP) | identidades MCP, rol, alcances y **huella sha256** del token | no hace falta: una huella no es recuperable |
| `admin_users` | usuario, correo de contacto, **hash scrypt** de la contraseña | no hace falta, por lo mismo |
| `mcp_settings` | `read_only`, allowlists, redes admitidas, dirección y Host de ITFlow | no son secretos |
| `mcp_secrets` | **API key de ITFlow** y cualquier secreto futuro que deba volver en claro | **sí**, AES-GCM con clave del entorno |
| `admin_audit` | toda acción administrativa: quién, qué, cuándo, desde dónde | no, y nunca valores de secretos |
| `.env` / `server.env` | `MCP_SECRET_KEY` y lo que arranca el proceso | la clave **nunca** entra en la base |

### Qué se cifra y qué no, con su razón

Cifrar una huella `sha256` no aporta nada: el servidor la compara en cada petición, así que
descifraría siempre, y la clave está en el mismo host que la base. Quien se lleve la base se lleva
el `.env`. Lo mismo para los hashes de contraseña, donde scrypt ya hace un trabajo mejor.

El cifrado se gana su sitio donde el secreto **debe volver en claro**, y eso hoy es exactamente uno:
la API key de ITFlow, que hay que enviarle a ITFlow en cada llamada. Ahí sí protege, y es el caso que
el owner tenía en mente.

| Aspecto | Decisión |
|---|---|
| Algoritmo | AES-GCM de `cryptography`, cifrado autenticado |
| Clave | `MCP_SECRET_KEY` en el entorno, 32 bytes en base64, **generada por el instalador** |
| Derivación | HKDF por tipo de secreto, para que un mismo texto cifrado no sirva en otro campo |
| Rotación de la clave | un subcomando que recifra con la clave nueva en una transacción |
| Si falta la clave | el proceso **no arranca**, con un error que la nombra y nunca la imprime |
| Respaldos | el respaldo de la base contiene secretos cifrados, así que **la clave no se guarda nunca junto al respaldo** |

### La migración

Una sola vez, hacia delante, dentro del `upgrade` a 1.5:

1. Leer `identities.toml` con el **mismo validador** que usa el arranque hoy.
2. Insertar identidades, huellas y alcances en las tablas nuevas, en una transacción.
3. Leer la API key de `ITFLOW_API_KEY_FILE`, cifrarla y guardarla.
4. Pasar `read_only`, allowlists y redes de `server.env` a `mcp_settings`.
5. Dejar los archivos originales **intactos** y renombrados a `.migrated`, para que el owner los
   borre a mano cuando esté conforme. El instalador no destruye lo que acaba de leer.
6. Verificar: cada identidad del TOML existe en la base con la misma huella, y la key descifrada
   coincide con la del archivo. Si algo no cuadra, **la migración falla y no se activa 1.5**.

## 6. Los techos que el panel no puede levantar

El owner amplió el alcance a «todo desde el panel» para la configuración de ITFlow. Eso no borra el
principio, lo acota: hay cosas que siguen teniendo un suelo duro, porque sin él un panel comprometido
se concede a sí mismo lo que quiera.

| Ajuste | Suelo o techo | Quién puede |
|---|---|---|
| `MCP_READ_ONLY=true` en `server.env` | **cerradura dura** | el panel no puede abrirla |
| Allowlist de clientes | el conjunto de `server.env` es el **máximo** | el panel elige un subconjunto |
| Allowlist de proyectos | ídem | ídem |
| Redes admitidas | el panel **puede** editarlas, pero no dejarlas vacías ni usar rangos más anchos que /16 o /48, que es lo que el validador ya exige | el panel, con confirmación |
| Dirección y Host de ITFlow | sin techo, por decisión del owner | el panel, reintroduciendo la key |
| API key de ITFlow | sin techo | el panel |
| Rol de una identidad | hasta `owner`, acotado por los techos de arriba | el panel |

Las redes son el caso delicado, porque el filtro de origen es la puerta más externa y corre **antes**
de autenticar. Dejar que el panel la edite es coherente con lo que pidió el owner; dejar que la
vacíe sería darle la llave de su propia cerradura. El suelo es el que el validador de configuración
ya aplica hoy, así que no hay regla nueva que inventar.

## 7. Usuarios del panel e identidades MCP son cosas distintas

Conviene no mezclarlas, porque el panel administra las dos:

| | Usuario del panel | Identidad MCP |
|---|---|---|
| Para qué | entrar al panel | que un agente use las herramientas |
| Credencial | usuario y contraseña | token Bearer |
| Dónde se guarda | hash scrypt en `admin_users` | huella sha256 en `auth` |
| Tiene rol | no, todos pueden lo mismo | sí: `reader`, `executor`, `orchestrator`, `owner` |
| Lo administra | otro administrador, desde el menú | cualquier administrador |

El menú de usuarios hace lo que el owner pidió: listarlos, cambiar el correo de contacto,
restablecer la contraseña, rotar las keys y **ver su auditoría** —último inicio de sesión correcto y
último intento fallido con fecha y dirección, intentos acumulados y bloqueo, cuándo se restableció
la contraseña y qué administrador lo hizo, cuándo se creó el usuario y por quién, y cuántas sesiones
tiene activas ahora (D-61)—. Reglas que no se negocian:

- **El panel no crea usuarios administradores**, ni ahora ni más adelante (D-60). El único camino de
  provisión es el subcomando `admin-create` del instalador, que es lo que la sección 10 ya decía.
  Crear un administrador es la acción con la que un panel comprometido se multiplica, y dejarla
  fuera no cuesta nada: para el TLS y para `MCP_SECRET_KEY` ya hay que entrar por SSH.
- El contador de intentos y las sesiones viven **en memoria**, y la pantalla lo dice. Lo que se
  persiste es el último intento fallido, no el contador. Mostrar un contador persistente sería
  fingir una persistencia que el diseño rechazó a propósito.

- **Nunca se muestra una contraseña ni una huella existente.** Restablecer es poner una nueva.
- **Un administrador no puede borrarse a sí mismo**, ni dejar el sistema con cero administradores.
- Restablecer una contraseña **cierra todas las sesiones** de ese usuario.
- Toda acción sobre un usuario va a `admin_audit`, con quién la hizo.

## 7b. Una API key de ITFlow por identidad

Añadido al alcance el 2026-12-12, por D-44.

Hoy el servidor usa **una sola key de ITFlow para todo el proceso**: `client.py` la revela una vez
y entra en las cabeceras por defecto del cliente httpx al construirlo, y los métodos del puerto
`ITFlowApi` no reciben la identidad, así que no existe un punto donde elegir otra. La consecuencia
está medida en ITFlow: toda escritura aparece como el usuario dueño de esa key. El log de ITFlow
dice `via API (Code)` con `log_user_id = 1`, y `ticket_replies.ticket_reply_by` llevará ese mismo
usuario en cada entrada de tiempo. **El nombre de la identidad MCP nunca llega a ITFlow**; vive
solo en la tabla de auditoría del MCP. Son dos capas y hacen falta las dos: la auditoría del MCP
dice qué agente llamó, el usuario de ITFlow dice qué aparece firmado dentro de ITFlow.

ITFlow soporta la otra mitad de forma nativa: `users.user_service_account` marca una cuenta de
servicio —no toma asiento del límite de agentes, no puede iniciar sesión en el navegador, y
desaparece de los selectores y de los correos de alerta— y el formulario de API key emite la key
«acting as» otro agente, sin iniciar sesión como él.

Lo que 1.5 debe poder guardar: una key de ITFlow **opcional y cifrada por identidad**, con el mismo
sobre y el mismo AAD que el resto de los secretos recuperables. `null` significa «usar la key del
proceso», que mantiene el comportamiento actual exacto y hace fiel la migración, porque
`identities.toml` no tiene ese campo y toda fila migrada empieza en `null`. La key del proceso
sigue en `server.env` como valor por defecto.

Tres cosas que esto arrastra y que aún no están resueltas:

| Arrastre | Por qué importa |
|---|---|
| Un cliente httpx por key | La garantía de **no reintentar un POST** y los timeouts son hoy por cliente, no por llamada |
| `itflow_health` pasa a ser por identidad | «ITFlow autorizó» y la fecha de expiración dejan de ser un hecho del proceso, y una identidad no debe aprender nada de la key de otra |
| El rol de ITFlow de cada key | Una key por agente permite un rol más estrecho, que sería un segundo techo independiente de nuestra política. La key actual es **Administrador** y expira el **2026-12-31** |

**Rechazado:** un proceso MCP por agente, que lo resolvería sin tocar código. `storage/database.py`
toma un `fcntl.flock` exclusivo durante toda la vida del proceso, así que tres procesos no pueden
compartir `operations.sqlite3`. Harían falta tres bases, y fragmentar la auditoría en tres ficheros
para comprar atribución es un mal cambio.

## 8. Recargar, no reiniciar — y no volver atrás

El owner pidió administración completa «desde el navegador», lo que incluiría reiniciar el servicio.
**El diseño no lo incluye, y esta es la razón:** reiniciar una unidad de systemd exige privilegios
que el usuario del servicio no tiene, y dárselos —aunque sea con una entrada de `sudoers` acotada—
convierte un panel comprometido en ejecución de comandos como root.

En su lugar, **recarga en caliente**: el proceso vuelve a leer la configuración de la base, la valida
completa y la intercambia de forma atómica. Si la validación falla, **no se intercambia nada** y el
panel muestra el error. Con la configuración en SQLite esto cubre más que antes: también la conexión
con ITFlow, que hoy exigiría reiniciar.

Lo único que sigue necesitando el instalador y una sesión de SSH es lo que arranca el proceso: TLS,
puerto, dirección de escucha y `MCP_SECRET_KEY`.

### Que «no hay rollback» sea verdad

El owner decidió que 1.5 no tiene rollback. Para que eso no sea solo una intención:

- El instalador **se niega** explícitamente a un `rollback` cuya versión de destino sea anterior a
  1.5, con un mensaje que lo explica. Hoy lo permitiría y dejaría una base que 1.0.x no entiende.
- El respaldo previo al `upgrade` se sigue tomando, porque sirve para análisis forense y para
  reconstruir a mano.
- La red de seguridad real de 1.5 es la **snapshot de Proxmox** antes del upgrade, más emitir tokens
  nuevos. Eso hay que decirlo en el runbook con estas palabras, no dejarlo implícito.

## 9. Cómo se escribe la configuración

Con la configuración en SQLite esto se simplifica: una **transacción** por cambio, y dentro de ella
la misma validación que usa el arranque. El panel no tiene validador propio; reusar el del arranque
es lo que garantiza que nunca guarda algo que impediría arrancar.

1. Validar el estado propuesto con el validador del arranque.
2. `BEGIN IMMEDIATE`, escribir, registrar en `admin_audit`, `COMMIT`.
3. **Recargar** en caliente y comprobar que la configuración activa es la esperada.
4. Si la recarga no cuadra, el panel lo muestra como **«hay cambios guardados sin cargar»**, nunca
   en silencio.

Un cambio a la vez, con un cerrojo en proceso: dos pestañas no se pisan, y la segunda recibe un
conflicto explícito en vez de mezclar.

## 9b. Lo que deja de funcionar como antes, y hay que escribir en el runbook

Después de que la importación corra —y corre **siempre**, por D-35, incluso con el panel
apagado— dos variables de `server.env` dejan de tener efecto:

| Variable | Qué pasa después de migrar |
|---|---|
| `ITFLOW_BASE_URL` | el valor efectivo viene de la base, por D-40 |
| `ITFLOW_HOST_HEADER` | igual |

El servidor **no avisa**: lee la base y el fichero queda ahí, con un valor que ya no manda. Quien
depure un reapuntado fallido va a editar `server.env`, reiniciar, y ver que nada cambia. Es la
clase de trampa que se descubre de madrugada y por alguien que no estuvo en esta conversación.

Tres obligaciones que salen de esto, y ninguna es de la ronda 1:

1. El **runbook** tiene que decir dónde vive cada valor **después** de migrar, no solo antes. La
   sección de instalación de hoy describe un mundo donde `server.env` es la única verdad.
2. El instalador debería **comentar o anotar** esas dos líneas en `server.env` al migrar, en vez
   de dejarlas con aspecto de activas. No borrarlas: la semilla de arranque de D-45 las necesita.
3. `itflow_health` ya reporta la fuente activa de la key por D-45. Que haga lo mismo con la
   dirección y el Host cuesta casi nada y cierra la pregunta «¿de dónde salió este valor?» sin
   entrar a la base.

Los techos de red **no** tienen este problema, y conviene decir por qué: `MCP_READ_ONLY`, las
listas de clientes y proyectos y `MCP_ALLOWED_SOURCES` siguen leyéndose del entorno en cada
arranque, y lo guardado solo puede ser un subconjunto. Medido en el código de la ronda 1: el
cargador rechaza con `ConfigError` si lo guardado excede el entorno, y para las redes exige
`subnet_of` contra el techo.

Y un detalle del despliegue real que el runbook tampoco dice: la configuración de red **no está en
`server.env`**. Vive en un segundo fichero, `/etc/miautrix-itflow-mcp/network.env`, que la unidad
carga después y que por tanto gana. Validar solo `server.env` valida una configuración que el
servicio no usa.

## 10. Autenticación y sesión

| Aspecto | Decisión | Por qué |
|---|---|---|
| Hash de contraseña | `hashlib.scrypt`, n=2^15, r=8, p=1, sal de 16 bytes | de la biblioteca estándar, auditado, suficiente |
| Sesión | cookie firmada `HttpOnly`, `Secure`, `SameSite=Strict`, estado **en memoria** | en memoria a propósito: un reinicio cierra todas las sesiones y un respaldo restaurado no resucita ninguna |
| Expiración | 30 minutos de inactividad, 8 horas en absoluto | — |
| Bloqueo | 5 intentos por usuario y por dirección, espera exponencial hasta 15 minutos, contador en memoria | frena la fuerza bruta sin estado persistente |
| Comparación | `hmac.compare_digest` en todo, también en el nombre de usuario | tiempo constante |
| CSRF | token por sesión en formulario y cabecera, más comprobación de `Origin` | `SameSite=Strict` no basta solo |
| Contraseña inicial | la fija el instalador al crear el primer administrador; **nunca** hay una por defecto | una contraseña por defecto en un panel expuesto a internet es indefendible |
| Longitud mínima | 16 caracteres | el panel puede habilitar escritura en producción |

### La invariante que separa los dos mundos

**Una cookie de sesión del panel nunca autoriza `/mcp`, y un token Bearer nunca autoriza el panel.**
Dos puertas independientes que no comparten credenciales ni código de decisión. Se prueba en los dos
sentidos (G09 y G10) y es condición de aceptación, no una recomendación.

## 11. Mitigaciones recomendadas

Ninguna cambia lo que el owner decidió.

| Mitigación | Qué da | Costo |
|---|---|---|
| **Reintroducir la API key al cambiar la dirección de ITFlow** | quien solo tenga el panel no puede usar el reapuntado para extraer la key guardada. Reduce mucho el tercer riesgo sin quitarle nada | un campo más en una pantalla que se usa casi nunca. **Entra en 1.5** |
| **Cloudflare Access** delante de `/` y `/login`, dejando `/mcp` fuera | un segundo factor real y un registro de accesos independiente | configuración en Cloudflare; un login más |
| `MCP_READ_ONLY=true` en `server.env` salvo en ventanas de escritura | la cerradura dura: el panel no puede habilitar escritura ni comprometido | cada ventana pide una sesión de SSH |

La primera la doy por incluida, porque es barata y ataca el riesgo que el owner aceptó. Las otras dos
son suyas.

## 12. Forma técnica

| Decisión | Valor |
|---|---|
| Dependencias nuevas | **una**: `cryptography`, pasa de transitiva a directa |
| Interfaz | HTML, CSS y JavaScript estáticos servidos desde el paquete; sin motor de plantillas, sin framework, sin paso de compilación |
| API | JSON bajo `/api/`, con las mismas respuestas sin detalle que ya usa el servidor |
| Rutas | `/` · `/login` · `/logout` · `/api/*` · `/static/*` · **`/mcp` y `/healthz` sin cambios** |
| Filtros existentes | el filtro de direcciones de origen y la validación de `Host` se aplican **también** al panel, antes de autenticar |
| Activación | `MCP_GUI_ENABLED`, por defecto **`false`** |
| Esquema | migración de esquema nueva, con `meta` llevando la versión como hoy |

Un `upgrade` a 1.5 con el panel desactivado migra los datos pero **no abre ninguna ruta nueva**:
mismo comportamiento para Claude Code y Codex.

## 13. Preguntas que quedan abiertas

Las cuatro de la primera redacción están respondidas. Quedan dos, menores, y ninguna bloquea empezar:

1. **¿Recuperación de contraseña por correo?** Hoy no la hay, y la sección 4 explica por qué. Si el
   owner la quiere, pide SMTP y es decisión aparte.
2. **¿Cuántos administradores al principio?** El diseño admite varios; el instalador crea uno.

## 14. Criterios de aceptación

Cada uno con evidencia medida, como A01–A18. Un caso que no se pueda medir no cuenta.

| ID | Caso | Debe ocurrir |
|---|---|---|
| G01 | `MCP_GUI_ENABLED=false` | `/` y `/login` devuelven 404; `/mcp` y `/healthz` idénticos a 1.0.2 |
| G02 | Panel sin sesión | toda ruta del panel y de `/api/` responde 401 o redirige; ningún dato en el cuerpo |
| G03 | Contraseña correcta | sesión abierta, cookie `HttpOnly` `Secure` `SameSite=Strict` |
| G04 | 6 intentos fallidos | el sexto se bloquea; el registro no contiene la contraseña ni su longitud |
| G05 | Sesión expirada | 401 y la cookie se invalida en el servidor, no solo en el navegador |
| G06 | Reinicio del servicio | todas las sesiones quedan cerradas |
| G07 | Acuñar un token MCP | se muestra **una vez**; la huella queda en la base; el valor no aparece en ningún registro ni respuesta posterior |
| G08 | Revocar una identidad | su token devuelve 401 **sin** reiniciar la unidad |
| G09 | Cookie del panel contra `/mcp` | 401 |
| G10 | Token Bearer válido contra `/api/` | 401 |
| G11 | Ampliar una allowlist más allá de `server.env` | rechazado con mensaje claro; nada cambia |
| G12 | `MCP_READ_ONLY=true` en `server.env` y conmutar a escritura | rechazado; la escritura sigue bloqueada |
| G13 | Dejar las redes admitidas vacías, o poner un /8 | rechazado por el validador del arranque |
| G14 | Configuración inválida | nada se guarda; el proceso sigue sirviendo con la anterior |
| G15 | Corte durante una escritura | la transacción no deja estado a medias |
| G16 | Dos pestañas a la vez | una gana, la otra recibe un conflicto explícito |
| G17 | Toda acción administrativa | una fila en `admin_audit` con quién, qué, cuándo y desde dónde, **sin** valores de secretos |
| G18 | Petición desde una dirección no admitida | rechazada **antes** de autenticar |
| G19 | Migración de 1.0.2 a 1.5 | cada identidad del TOML aparece en la base con la misma huella; la key descifrada coincide con el archivo; los originales quedan como `.migrated` |
| G20 | Migración que no verifica | falla y **1.5 no se activa** |
| G21 | `rollback` de 1.5 a 1.0.x | **rechazado** con un mensaje que lo explica |
| G22 | API key en reposo | el archivo de base no contiene la key en claro; un volcado hexadecimal lo demuestra |
| G23 | Falta `MCP_SECRET_KEY` | el proceso no arranca y el error la nombra sin imprimirla |
| G24 | Rotar `MCP_SECRET_KEY` | los secretos se recifran y siguen descifrándose; el anterior ya no sirve |
| G25 | Cambiar la dirección de ITFlow sin reintroducir la key | rechazado |
| G26 | Restablecer una contraseña | las sesiones de ese usuario quedan cerradas |
| G27 | Borrar el último administrador, o uno a sí mismo | rechazado |
| G28 | Buscar texto de un ticket en todo el panel y su API | no aparece en ninguna respuesta |
| G29 | Revisión de dependencias | solo `cryptography` se añade, sin vulnerabilidades conocidas |
| G30 | `upgrade` con el panel desactivado | ningún cambio observable para Claude Code ni Codex |

### Evidencia medida, criterio por criterio

Todo en la rama `comarcat/gui-1-5`, medido el 2026-12-13 por el arquitecto y no tomado del reporte del worker.
En `d743705` (ronda 4): `pytest` 1168 aprobadas y 17 omitidas con salida 0. En `0768db6` (ronda 5):
`pytest` **1175 aprobadas y 17 omitidas** con salida 0, `ruff check` 0, `ruff format --check` 0 con
97 ficheros, `mypy --strict` 0 sobre 27 ficheros.

> **Trazabilidad completa desde el 2026-12-13.** La tabla de abajo cubria quince de los treinta
> criterios. Los treinta viven ahora en `tests/panel/test_gui_criteria_traceability.py`, que
> ademas **comprueba que cada prueba citada existe**, de modo que renombrar o borrar una rompe la
> suite en vez de dejar una tabla mintiendo. Para saber que prueba mide G17, basta
> `grep G17 tests/`.

| ID | Prueba que lo mide |
|---|---|
| G07 | `test_g07_identity_token_is_returned_once_and_never_audited` — comprueba la huella, y que el token no está en `admin_audit`, ni en cinco respuestas posteriores, ni en los registros, **ni su longitud** |
| G08 | `test_g08_revocation_reloads_runtime_and_removes_identity` |
| G11 | `test_g11_allowlist_above_environment_ceiling_changes_nothing` |
| G12 | `test_g12_environment_read_only_cannot_be_opened` |
| G13 | `test_g13_empty_and_wide_source_networks_are_rejected` |
| G14 | `test_g14_invalid_settings_leave_database_and_active_generation_unchanged` |
| G15 | `test_g15_database_failure_rolls_back_settings_and_audit` |
| G16 | `test_g16_simultaneous_settings_requests_conflict_instead_of_merging` |
| G23 | `test_g23_missing_encryption_key_names_variable_without_echoing_it` y `test_g23_missing_key_prevents_server_context_start` |
| G24 | `test_g24_secret_rotation_reencrypts_and_rejects_old_key` y `test_g24_rotation_cli_reciphers_secret_for_new_environment_key` |
| G25 | `test_g25_itflow_address_change_requires_a_reentered_key` |
| G29 | Comparado el conjunto de paquetes de `uv.lock` entre `main` y esta rama: **idéntico**, sin un solo paquete nuevo. `cryptography` ya estaba resuelto en `main` como transitiva en **51.0.1**, y pasa a directa con `>=44,<52`, rango que admite exactamente la versión ya fijada. Los avisos públicos más recientes del paquete se corrigen en 49.0.0 y 50.0.0, ambas anteriores; ninguno nombra 51.0.1 |

| G19 | `test_installer_migrates_legacy_inputs_and_generates_secret_key` (ronda 5) |
| G20 | `test_upgrade_does_not_activate_15_when_legacy_verification_fails` (ronda 5) |
| G21 | `test_rollback_refuses_a_pre_15_release_before_database_restore` (ronda 5) |

La ronda 5 añade además `test_secret_key_is_preserved_when_already_present`. Las cuatro **corren en
Windows**, no se omiten: comprobado ejecutándolas por nombre, 4 aprobadas, 0 omitidas. El resto del
fichero `tests/deploy/` sí omite 12 casos por rutas y enlaces POSIX, y ninguno de ellos es de esta
ronda.

**Pruebas de la interfaz, y lo que valen:** la ronda 6 las corre con un arnés de Node
(`tests/panel/panel_ui_harness.cjs`) que ejecuta `panel.js` contra un DOM falso. Mide la lógica del
guion, no que la página se monte en un navegador de verdad, y **se omite en silencio si Node no está
instalado**. El arquitecto cerró esa parte por su cuenta: los 27 identificadores que el arnés usa
existen los 27 en `index.html`, comprobado leyendo el fichero. Conviene no olvidar que una prueba
que puede desaparecer sin fallar no protege nada en la máquina donde desaparece.

**Pendiente, y por qué:** G22 exige un volcado hexadecimal del fichero de base **en el servidor**,
así que no se puede cerrar antes de instalar.

**Una deuda de trazabilidad que conviene no olvidar:** los criterios de la ronda 3 —G01 a G06, G09,
G10, G17, G18, G26 a G28 y G30— están cubiertos por pruebas cuyos nombres **no llevan el ID del
criterio**, así que hoy nadie puede ir del criterio a la prueba sin leer el fichero entero. La tabla
de arriba solo nombra lo que se puede mapear. Antes de la aceptación de 1.5 hay que cerrar esa
correspondencia, o la tabla miente por omisión.

## 15. Decisiones

En `PROJECT_MANAGEMENT.md`. D-28, D-29, D-31, D-32 y D-34 siguen vigentes de la primera redacción.

| ID | Decisión |
|---|---|
| D-30 | **Sustituida por D-35.** Decía que las identidades se quedaban en `identities.toml` |
| D-33 | **Enmendada por D-39.** Decía «ninguna dependencia nueva» |
| D-35 | Identidades, tokens, usuarios del panel y configuración **migran a SQLite**, siempre y solo hacia delante |
| D-36 | **1.5 no tiene rollback.** El instalador rechaza volver a una versión anterior, y la red de seguridad es la snapshot de Proxmox más emitir tokens nuevos. A revisar cuando haya terceros con tokens |
| D-37 | El panel administra **usuarios del panel** además de identidades MCP: listar, correo, restablecer contraseña, rotar keys. Sin roles de administración, y sin correo saliente |
| D-38 | `admin_audit` vive **en la base del MCP**, por decisión del owner. Consecuencia aceptada: un análisis sobre un respaldo anterior verá un rastro administrativo anterior |
| D-39 | Los secretos **recuperables** se cifran con AES-GCM y clave `MCP_SECRET_KEY` del entorno; las huellas y los hashes **no** se cifran, porque no son recuperables. Esto declara `cryptography` como dependencia directa |
| D-40 | La configuración de ITFlow —API key, dirección y Host— es **editable entera desde el panel**, por decisión del owner, con la condición de que cambiar la dirección obligue a reintroducir la API key |
| D-41 | El panel **no muestra ningún contenido de ITFlow**. Elimina el riesgo de renderizar texto de clientes en un panel expuesto a internet |

## 16. Lo que falta antes de construir

1. Una **revisión independiente de este documento**, antes de la primera línea de código. El
   proyecto lleva 51 defectos registrados y 41 se cazaron en revisión antes de integrar. ERR-051, de
   hoy, refuerza el argumento: era invisible, vaciaba la auditoría de los intentos denegados en
   producción, y lo encontró una medición en el servidor, no una prueba. Un panel que puede habilitar
   escritura merece ese escrutinio desde el diseño.
2. Decidir si Cloudflare Access entra en 1.5 o después.
3. Las dos preguntas menores de la sección 13.

Nada de 1.5 empieza antes de que 1.0.x esté aceptado: A01–A18 con evidencia, el respaldo de ITFlow,
el `rollback` probado en el LXC —que para 1.0.x sigue existiendo— y la aceptación formal siguen
pendientes y son prioridad.
