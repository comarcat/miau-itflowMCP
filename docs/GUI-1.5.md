# Definición del panel de administración — versión 1.5

Estado: **definición aprobada en sus tres ejes, sin construir**. Fecha: 2026-12-12.
Decidido por el owner; redactado por el arquitecto. Nada de este documento está implementado.

Este documento define *qué* se construye y *por qué*, con el detalle suficiente para que una
revisión independiente pueda rechazarlo antes de escribir código. No es un plan de tareas.

---

## 1. Por qué existe

Hoy administrar el MCP es editar un TOML por SSH y reiniciar un servicio. Eso funciona para dos
identidades de lectura. No funciona para lo que viene: identidades por proyecto, tokens que rotan,
alcances que cambian, y operaciones en estado `unknown` que alguien tiene que conciliar a mano
mirando la base de auditoría.

El panel resuelve tres cosas que hoy solo se hacen con una sesión de SSH:

1. **Ver** qué ha hecho cada agente: auditoría, operaciones, salud, alcance efectivo.
2. **Administrar** identidades: crear, acotar y revocar, con su token.
3. **Operar**: conmutar el modo de escritura y las allowlists globales.

## 2. Lo que el owner decidió

| Eje | Decisión | Alternativas descartadas |
|---|---|---|
| Alcance | **Administración completa**, incluido conmutar el modo de escritura y las allowlists | Solo observar; observar + identidades |
| Exposición | **Raíz del mismo hostname**: panel en `https://mcp-flow.miautrix.tech/`, MCP intacto en `/mcp` | Hostname aparte; solo LAN |
| Autenticación | **Formulario con sesión**: contraseña hasheada, cookie firmada, expiración, cierre de sesión y bloqueo por intentos | HTTP Basic; formulario + TOTP |

## 3. El riesgo de esa combinación, dicho una sola vez

Las tres decisiones por separado son razonables. **Juntas** describen un panel que puede habilitar
escritura en el ITFlow de producción, alcanzable desde internet, con un solo factor, y cuya
contraseña Cloudflare ve en claro porque termina el TLS (S-16).

Un intruso que entre al panel no solo lee: habilita escritura, se acuña un token de rol `owner` y
escribe en ITFlow con él. Es el escalón de privilegio más grande que ha tenido este proyecto, y
nace de la suma de los tres ejes, no de ninguno.

Lo digo una vez y sigo adelante: la decisión es del owner y el diseño que viene la respeta. Lo que
hace el diseño es poner **techos que el panel no puede levantar** (sección 6), de modo que el daño
máximo de un panel comprometido quede acotado por lo que el instalador autorizó, no por lo que el
atacante quiera. La sección 11 lista las tres mitigaciones que recomiendo encima, cada una con su
costo.

## 4. Qué NO hace, a propósito

- **No edita datos de ITFlow.** Ni tickets, ni proyectos, ni documentos. Para eso están las
  herramientas MCP, con su auditoría y su idempotencia. El panel administra el MCP, no ITFlow.
- **No aprueba gates humanos.** Sigue siendo la regla más antigua del proyecto y el panel no la
  toca.
- **No muestra ningún secreto almacenado**, porque no hay ninguno: ni API key de ITFlow, ni tokens.
  Solo huellas.
- **No gestiona usuarios múltiples ni roles de administración.** Un administrador, una contraseña.
  Multiusuario es un proyecto distinto y se dice en la sección 12.
- **No recupera contraseñas.** Sin correo, sin preguntas de seguridad. Se restablece por SSH.
- **No reinicia la unidad de systemd.** Ver sección 7: lo que hace es recargar en caliente, que
  cubre todo lo que el panel puede cambiar, sin pedir privilegios.

## 5. Dónde viven las cosas, y la corrección a una suposición

El owner preguntó si las keys se guardan en SQLite. **No.** Ni en 1.0.1 ni en 1.5.

| Almacén | Dueño y modo | Qué guarda | Lo toca el panel |
|---|---|---|---|
| `identities.toml` | `USER:USER 0600` | nombre, rol, alcances, **sha256** del token | **sí**, escritura atómica |
| `runtime.toml` *(nuevo en 1.5)* | `USER:USER 0600` | `read_only`, allowlists de cliente y proyecto | **sí** |
| `auth.toml` *(nuevo en 1.5)* | `USER:USER 0600` | usuario y **hash scrypt** de la contraseña | **sí**, al cambiarla |
| SQLite (`MCP_DB_PATH`) | `USER:USER` | `operations`, `operation_steps`, `audit`, `projects_created`, `meta`, y `admin_audit` *(nuevo)* | solo lee, salvo `admin_audit` |
| `server.env` | `root:root 0600` | la configuración de instalación, que fija los **techos** | **no**, nunca |

### Por qué las identidades NO se mueven a SQLite

Es la decisión de diseño menos obvia de este documento, así que va con su razón.

El instalador **respalda la base SQLite antes de cada `upgrade`**, automáticamente. Si las
identidades vivieran ahí, restaurar un respaldo —algo que un `rollback` hace sin preguntar— **haría
revivir tokens revocados**, en silencio y sin que nadie lo pidiera. Un token que se revocó por
sospecha de fuga volvería a valer tras un rollback rutinario.

Mientras las identidades vivan en un archivo que el respaldo automático no incluye, revocar es
definitivo. Se paga con escrituras de archivo en vez de transacciones, y por eso la sección 8 exige
escritura atómica con validación previa al intercambio.

Esta razón se registra como **D-30** y cualquier propuesta futura de mover identidades a la base de
datos tiene que responderla primero.

## 6. Los techos que el panel no puede levantar

Principio: **`server.env` restringe, el panel solo puede restringir más.** El valor efectivo es la
intersección, nunca la unión.

| Ajuste | En `server.env` (instalador, root) | Lo que el panel puede hacer |
|---|---|---|
| `MCP_READ_ONLY=true` | **cerradura dura** | nada: la escritura queda imposible desde el panel |
| `MCP_READ_ONLY=false` | permite decidir | conmutar entre escritura y solo lectura |
| `MCP_ALLOWED_CLIENT_IDS` | conjunto máximo | elegir un **subconjunto** |
| `MCP_ALLOWED_PROJECT_IDS` vacío | sin restricción | **imponer** una lista |
| `MCP_ALLOWED_PROJECT_IDS` con lista | conjunto máximo | elegir un subconjunto |
| Roles de identidad | — | cualquiera hasta `owner`, acotado por los techos de arriba |

Consecuencia que conviene entender: para que el panel pueda habilitar escritura, alguien con root
tiene que haber puesto `MCP_READ_ONLY=false` en `server.env` por SSH. El panel conmuta dentro de lo
que el instalador ya autorizó. **Una instalación nueva es inmune al panel en este punto**, porque
el valor por defecto es `true`.

El mismo principio al revés: el panel **no** puede dar acceso a un cliente de ITFlow que el
instalador no haya listado. Un panel comprometido no descubre clientes nuevos.

## 7. Recargar, no reiniciar

El owner pidió administración completa «desde el navegador», lo que incluiría reiniciar el servicio.
**El diseño no lo incluye, y esta es la razón:** reiniciar una unidad de systemd exige privilegios
que el usuario del servicio no tiene, y dárselos —aunque sea con una entrada de `sudoers` acotada—
convierte un panel comprometido en ejecución de comandos como root.

En su lugar, **recarga en caliente**: el proceso vuelve a leer `identities.toml` y `runtime.toml`,
los valida completos y los intercambia de forma atómica. Si la validación falla, **no se intercambia
nada** y el panel muestra el error; la configuración anterior sigue en pie.

Eso cubre el 100% de lo que el panel puede cambiar. Lo que de verdad necesita un reinicio —TLS,
puerto, dirección de escucha, rutas de ITFlow— vive en `server.env`, que el panel no toca, y se
cambia con el instalador como hoy.

Si el owner quiere además el botón de reinicio, es una decisión nueva, con su propia entrada de
riesgo, y pediría un ayudante privilegiado mínimo con una sola acción permitida. **Lo recomiendo
en contra.**

## 8. Cómo se escriben los archivos

Toda escritura del panel sigue la misma secuencia, sin excepciones:

1. **Validar** el contenido propuesto con el mismo validador que usa el arranque. El panel no tiene
   un validador propio: reusar el del arranque es lo que garantiza que nunca escribe algo que
   impediría arrancar.
2. Escribir en un temporal **en el mismo directorio**, con el modo final ya puesto.
3. `fsync` del temporal, `rename` sobre el destino, `fsync` del directorio.
4. **Recargar** en caliente y verificar que la configuración activa es la esperada.
5. Registrar la acción en `admin_audit`.

Si cualquier paso falla, el destino queda intacto. Si falla el paso 4 con el archivo ya
intercambiado, el panel lo dice con claridad y deja el archivo nuevo en su sitio: el proceso sigue
con la configuración anterior cargada y un reinicio aplicaría la nueva. Ese estado se muestra en el
panel como **«hay cambios escritos sin cargar»**, nunca en silencio.

Una escritura a la vez, con un cerrojo en proceso: dos pestañas no se pisan.

## 9. Autenticación y sesión

| Aspecto | Decisión | Por qué |
|---|---|---|
| Hash de contraseña | **`hashlib.scrypt`** de la biblioteca estándar, n=2^15, r=8, p=1, sal de 16 bytes | argon2id sería mejor, pero `argon2-cffi` es una dependencia nueva y 1.5 no añade ninguna (sección 10). scrypt en la estándar es defendible y auditado |
| Sesión | cookie firmada con `HttpOnly`, `Secure`, `SameSite=Strict`, y estado **en memoria** | en memoria a propósito: un reinicio cierra todas las sesiones, y un respaldo restaurado no puede resucitar ninguna |
| Expiración | 30 minutos de inactividad, 8 horas en absoluto | — |
| Bloqueo | 5 intentos fallidos por usuario y por dirección, espera exponencial hasta 15 minutos, contador en memoria | frena la fuerza bruta sin añadir estado persistente |
| Comparación | `hmac.compare_digest` en todo, también en el nombre de usuario | tiempo constante |
| CSRF | token por sesión en formulario y cabecera, más comprobación de `Origin` | `SameSite=Strict` no basta solo |
| Contraseña inicial | la fija el instalador o un subcomando, **nunca** hay una por defecto | una contraseña por defecto en un panel expuesto a internet es indefendible |
| Longitud mínima | 16 caracteres, y se rechazan las de listas públicas de filtraciones comunes | el panel puede habilitar escritura en producción |

### La invariante que separa los dos mundos

**Una cookie de sesión del panel nunca autoriza `/mcp`, y un token Bearer nunca autoriza el panel.**
Son dos puertas independientes que no comparten credenciales ni código de decisión. Esto se prueba
en los dos sentidos (G09 y G10 en la sección 13) y es condición de aceptación, no una
recomendación.

## 10. Forma técnica

| Decisión | Valor |
|---|---|
| Dependencias nuevas en tiempo de ejecución | **ninguna** |
| Interfaz | HTML, CSS y JavaScript estáticos, servidos desde el paquete; sin motor de plantillas, sin framework de frontend, sin paso de compilación |
| API | JSON bajo `/api/`, con las mismas respuestas sin detalle que ya usa el servidor |
| Rutas | `/` panel · `/login` · `/logout` · `/api/*` · `/static/*` · **`/mcp` y `/healthz` sin cambios** |
| Filtros existentes | el filtro de direcciones de origen y la validación de `Host` se aplican **también** al panel, antes de la autenticación |
| Activación | `MCP_GUI_ENABLED`, **por defecto `false`** |

Lo de «ninguna dependencia nueva» no es purismo: la revisión de seguridad y dependencias de 3.1b se
cerró sin vulnerabilidades conocidas, y mantener eso barato vale más que la comodidad de una
plantilla.

Un `upgrade` de 1.0.x a 1.5 **no cambia nada** mientras `MCP_GUI_ENABLED` siga en `false`: mismas
rutas, mismo comportamiento, ningún oyente nuevo. El panel es opt-in.

## 11. Mitigaciones que recomiendo encima

Ninguna cambia las decisiones del owner; las tres se pueden añadir después.

| Mitigación | Qué da | Qué cuesta |
|---|---|---|
| **Cloudflare Access** delante de `/` y `/login`, dejando `/mcp` fuera | un segundo factor real y un registro de accesos independiente del MCP, sin tocar los clientes | configuración en Cloudflare; el owner pasa por un login más |
| **TOTP** en el panel | segundo factor que no depende de Cloudflare | implementación propia, y es la opción que el owner descartó |
| `MCP_READ_ONLY=true` en `server.env` salvo durante una ventana de escritura | la cerradura dura de la sección 6: el panel no puede habilitar escritura ni comprometido | cada ventana de escritura pide una sesión de SSH |

La tercera es la más barata y la más efectiva, y no requiere escribir nada.

## 12. Preguntas abiertas para el owner

1. ¿Multiusuario? Hoy el diseño es **un** administrador. Si quiere una cuenta por persona, con
   quién hizo qué en `admin_audit`, es un alcance mayor y conviene decidirlo antes de empezar.
2. ¿`admin_audit` en la misma base que la auditoría del MCP, o en una aparte? Misma base es más
   simple; aparte sobrevive a un rollback de la base del MCP.
3. ¿El panel debe poder ver el **contenido** de las operaciones registradas, que puede incluir texto
   de tickets de ITFlow? Ese texto es dato no confiable y ya se escapa al renderizarlo, pero es
   información de clientes en un panel expuesto a internet.
4. ¿Numeración? Esto es **1.5** por decisión suya. 1.1 y 1.2 siguen siendo lo que la definición
   original llamaba v0.2 y v0.3, y no están construidos; 1.3 y 1.4 quedan libres. El panel no
   depende de ninguno de los dos, así que puede construirse antes.

## 13. Criterios de aceptación

Cada uno con evidencia medida, como A01–A18. Un caso que no se pueda medir no cuenta.

| ID | Caso | Debe ocurrir |
|---|---|---|
| G01 | `MCP_GUI_ENABLED=false` | `/` y `/login` devuelven 404; `/mcp` y `/healthz` idénticos a 1.0.1 |
| G02 | Panel sin sesión | toda ruta del panel y de `/api/` redirige o devuelve 401; ningún dato en el cuerpo |
| G03 | Contraseña correcta | sesión abierta, cookie `HttpOnly` `Secure` `SameSite=Strict` |
| G04 | 6 intentos fallidos | el sexto se bloquea; el registro no contiene la contraseña ni su longitud |
| G05 | Sesión expirada | 401 y la cookie se invalida en el servidor, no solo en el navegador |
| G06 | Reinicio del servicio | todas las sesiones quedan cerradas |
| G07 | Acuñar un token | se muestra **una vez**; el `sha256` queda en `identities.toml`; el valor no aparece en ningún registro ni respuesta posterior |
| G08 | Revocar una identidad | su token devuelve 401 **sin** reiniciar la unidad |
| G09 | Cookie de sesión del panel contra `/mcp` | 401 |
| G10 | Token Bearer válido contra `/api/` del panel | 401 |
| G11 | Intentar ampliar una allowlist más allá de `server.env` | rechazado con mensaje claro; el archivo no cambia |
| G12 | `MCP_READ_ONLY=true` en `server.env` y conmutar a escritura desde el panel | rechazado; la escritura sigue bloqueada |
| G13 | Escribir una configuración inválida | nada se intercambia; el proceso sigue sirviendo con la anterior |
| G14 | Corte de energía simulado durante la escritura | el archivo queda íntegro: el anterior o el nuevo, nunca a medias |
| G15 | Dos pestañas escribiendo a la vez | una gana, la otra recibe un conflicto explícito; ninguna mezcla |
| G16 | Toda acción administrativa | una fila en `admin_audit` con quién, qué, cuándo y desde dónde, **sin** valores de secretos |
| G17 | Texto de ITFlow en el panel | se muestra escapado; un `<script>` guardado en un ticket no se ejecuta |
| G18 | Petición desde una dirección fuera de `MCP_ALLOWED_SOURCES` | rechazada **antes** de la autenticación |
| G19 | Revisión de dependencias | sigue sin dependencias nuevas en tiempo de ejecución |
| G20 | `upgrade` de 1.0.1 a 1.5 con el panel desactivado | ningún cambio observable para Claude Code ni Codex |

## 14. Decisiones que esta definición añade

Se registran en `PROJECT_MANAGEMENT.md` como D-28 a D-34.

| ID | Decisión |
|---|---|
| D-28 | Habrá panel de administración en **1.5**, con administración completa, en la raíz del mismo hostname, con formulario y sesión. Decidido por el owner el 2026-12-12 |
| D-29 | El panel **no edita datos de ITFlow** y no aprueba gates humanos |
| D-30 | Las identidades **siguen en `identities.toml`**, no en SQLite, porque el respaldo automático de la base haría revivir tokens revocados en un rollback |
| D-31 | `server.env` fija techos y el panel solo puede restringir: el valor efectivo es la **intersección**. Un panel comprometido no amplía el alcance de la instalación |
| D-32 | El panel **recarga en caliente** y no reinicia la unidad de systemd; no se le concede ningún privilegio |
| D-33 | **Ninguna dependencia nueva** en tiempo de ejecución; scrypt de la biblioteca estándar en lugar de argon2id |
| D-34 | El panel es **opt-in** (`MCP_GUI_ENABLED=false` por defecto) y un upgrade no lo activa |

## 15. Lo que falta antes de construir

1. Respuesta del owner a las cuatro preguntas de la sección 12.
2. Una revisión independiente de **este documento**, antes de la primera línea de código. El
   proyecto lleva 50 defectos registrados y 41 se cazaron en revisión antes de integrar; un panel
   que puede habilitar escritura en producción merece ese mismo trato desde el diseño.
3. Decidir si las mitigaciones de la sección 11 entran en 1.5 o después.

Nada de 1.5 empieza antes de que 1.0.x esté aceptado: A01–A18 con evidencia, el respaldo de ITFlow,
el `rollback` probado en el LXC y la aceptación formal siguen pendientes y son prioridad.
