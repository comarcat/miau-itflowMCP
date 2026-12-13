# Notas de versión — Miautrix ITFlow MCP

## 1.6.0 — 2026-12-13

Licencia: AGPL-3.0-or-later · Versión **menor** de la línea 1.5, **sin rollback** como toda ella.

Completa el panel. 1.5.0 llevaba la API de identidades y de configuración pero solo dos pantallas,
así que acuñar una key o editar un ajuste solo era posible por HTTP. Esta versión añade las
pantallas de identidades y de configuración, y convierte el volcado de auditoría en una tabla con
búsqueda y paginación que filtra **en el servidor**.

No hay botón de reiniciar el servicio, y la pantalla ahora explica por qué: reiniciar una unidad de
systemd exige privilegios que el usuario del servicio no tiene, y dárselos convierte un panel
comprometido en ejecución de comandos como root. Los cambios de configuración entran por recarga en
caliente, que es lo que ese botón habría servido para conseguir.

Corrige dos mensajes que inducían a error, los dos encontrados instalando 1.5.0: `status` anunciaba
un rollback que el instalador rechaza, y `admin-create` ocultaba a root la causa de su propio fallo.

## 1.5.0 — 2026-12-13

Licencia: AGPL-3.0-or-later · Versión **menor**, **sin rollback**, **aún no instalada**.

Esta versión mueve la configuración del servidor a SQLite y añade un panel de administración, que
viene **apagado** (`MCP_GUI_ENABLED=false`). Con el panel apagado el upgrade migra los datos y **no
abre ninguna ruta nueva**: el comportamiento para Claude Code y Codex es idéntico al de 1.2.

Lo que el panel permite cuando se enciende: administrar los usuarios del propio panel —incluida su
auditoría por usuario—, acuñar y revocar identidades MCP, y editar la configuración de ITFlow. Lo
que **no** permite, a propósito: crear administradores, reiniciar el servicio, levantar los techos de
`server.env`, y mostrar cualquier contenido de ITFlow.

**Tres cosas que hay que leer antes de actualizar, y no después:**

1. **No hay vuelta atrás.** El instalador rechaza un `rollback` por debajo de 1.5, porque 1.0.x no
   entiende la base que 1.5 deja. La red de seguridad es la **snapshot de Proxmox** antes del
   upgrade, más emitir tokens nuevos. El respaldo previo se sigue tomando, pero sirve para análisis
   forense, no para volver con un comando.
2. **La migración corre siempre** y verifica lo que importó. Si una huella o la API key no coinciden
   con el archivo original, **falla y 1.5 no se activa**. Los originales quedan como `.migrated`.
3. **Después de migrar, `ITFLOW_BASE_URL` e `ITFLOW_HOST_HEADER` dejan de mandar**: el valor efectivo
   viene de la base. El instalador anota esas dos líneas para que no parezcan activas, e
   `itflow_health` dice de dónde sale cada valor. Los techos —`MCP_READ_ONLY`, las allowlists y las
   redes admitidas— **siguen mandando desde el entorno**.

Dependencias: `cryptography` pasa de transitiva a directa. No entra ningún paquete nuevo en el árbol.

## 1.2.0 — 2026-12-13

Licencia: AGPL-3.0-or-later · Versión **menor**: añade herramientas opcionales de credenciales.

El servidor puede listar metadatos de credenciales y crearlas o actualizarlas. Al leer, ITFlow
entrega la contraseña y la semilla OTP descifradas al proceso MCP; el servidor las descarta antes
de construir cualquier resultado. El nombre de usuario sí se devuelve. La creación genera una
contraseña de 32 caracteres en el servidor, salvo que se solicite explícitamente guardar una
contraseña que ya pasó por el modelo.

Para habilitar las tres herramientas, el operador debe configurar `ITFLOW_DECRYPT_PASSWORD` o
`ITFLOW_DECRYPT_PASSWORD_FILE` en el servidor. El archivo debe tener permisos 0600 o más
restrictivos. Si ambas variables se definen, el arranque falla. No se habilitan rutas de borrado,
archivo ni desarchivo.

Si el operador no configura esa contraseña, las herramientas de credenciales no se registran y
`itflow_health` informa que la función no está configurada. No hay migración de base de datos:
dejar la configuración como está mantiene el servidor igual que antes.

### Límites que conviene conocer

- Las credenciales comparten la clave maestra del sitio, así que las creadas aquí también se
  pueden leer en la interfaz de ITFlow y con otras API keys.
- ITFlow limita a 350 bytes los campos en claro de usuario, contraseña y semilla OTP. El MCP valida
  el usuario y la contraseña antes de escribir.
- Una contraseña explícita de creación o rotación ya pasó por el modelo. Se recomienda el modo
  generado, que solo almacena el valor y devuelve metadatos. La escritura se relee para verificar
  los campos disponibles; la contraseña no se vuelve a leer para compararla.

### Actualización

Configurar una de las dos variables para habilitar las herramientas. Sin esa configuración no hay
cambios en el registro de herramientas ni llamadas nuevas a ITFlow.
## 1.1.3 — 2026-12-13

Licencia: AGPL-3.0-or-later · Corrección de **seguridad**, recomendada.

Sin migración de base de datos y sin variables nuevas. Si ninguna de sus identidades usa
`project_ids` con una lista de proyectos, nada cambia para usted.

### Qué estaba mal

Una identidad podía nombrar sus proyectos y alcanzar otros de todas formas. La excepción «este
proyecto lo creó el propio MCP» se aplicaba a cualquier identidad de rol `orchestrator` u `owner`,
también a las que declaraban una lista, de modo que la lista dejaba de restringir en cuanto el
servidor creaba un proyecto.

Se midió en producción, no en una prueba: una identidad con `project_ids = [2]` leyó los siete
tickets del proyecto 1 y pasó la autorización de escritura sobre uno de ellos. No se modificó
nada, porque el valor enviado ya era el que el ticket tenía, pero la puerta se abrió igual.

### Qué cambia

La excepción solo alcanza a una identidad que escribe `project_ids = []`, es decir a la que no
reclama ningún proyecto propio y pide lo que el servidor cree. Una lista explícita es una lista
blanca y significa exactamente eso.

Y una identidad restringida solo por `ticket_ids` ya no recibe proyectos completos, que es lo que
la documentación afirmaba desde el principio.

### Lo que esto le cuesta

Una identidad con lista explícita ya no puede crear un proyecto nuevo y trabajar en él. El arreglo
que lo devolvería —registrar qué identidad creó cada proyecto y acotar la excepción a ella— está
anotado como deuda y no se hizo aquí.

## 1.1.2 — 2026-12-12

Licencia: AGPL-3.0-or-later · Corrección menor, y una mejora interna que vale más que ella.

### Qué cambia para quien lo usa
- Los bloqueadores de `resolve_work_package` devolvían el id del contacto como cadena (`"44"`), así
  que comparar ese id contra un entero no casaba nunca. Ahora es un entero (ERR-056).

### Lo importante de esta versión es interno
El doble de pruebas devuelve ahora cadenas en los escalares de toda lectura, como hace ITFlow de
verdad. Esa indulgencia era la causa común de ERR-051 y ERR-054, los dos encontrados a mano en
producción y no por la suite. El mismo día que el doble cambió, encontró ERR-056 sin que nadie lo
buscara.

## 1.1.1 — 2026-12-12

Licencia: AGPL-3.0-or-later · Corrección de **texto**: ninguna llamada cambia de comportamiento.

La descripción del parámetro `phase_id` afirmaba que el servidor no puede listar las fases. Puede:
`get_project` las devuelve desde 1.1.0. Quien leyera solo esa frase podía concluir que tenía que
sacar los ids de la interfaz de ITFlow. Ahora las dos descripciones remiten a `get_project` y
dicen que las fases no se escriben desde el MCP.

Actualizar es opcional si ya se sabe de dónde salen los ids.

## 1.1.0 — 2026-12-12

Licencia: AGPL-3.0-or-later · Versión **menor**: añade campos, no cambia ninguno.

Las 26 herramientas y los endpoints siguen iguales. No hay migración de base de datos, no hay
variables nuevas de entorno y ninguna llamada que funcionara antes cambia de comportamiento.

### Qué cambia para quien lo usa

Los proyectos de ITFlow se organizan en fases. Hasta ahora había que crear el paquete de trabajo
y moverlo a su fase a mano en la interfaz, porque el MCP no leía ni escribía fases.

- `get_project` devuelve ahora `phases` con el id, el número, el nombre, las fechas, el
  presupuesto de horas, el cierre y las cuentas de tickets de cada fase. Ese `project_phase_id`
  es el valor que toman las herramientas de paquete de trabajo.
- `create_work_package` acepta `phase_id`: el ticket nace en la fase.
- `update_work_package` acepta `phase_id`: mueve el ticket de fase, y `0` lo saca de todas.

Las fases son de solo lectura. El MCP no crea, renombra, reordena ni cierra una fase, porque
ITFlow no expone ninguna escritura de fases: eso se sigue haciendo en su interfaz.

### Límites que conviene conocer

- Si la fase no pertenece al proyecto, **ITFlow** rechaza la petición y no escribe nada: la
  respuesta es `upstream_rejected` con `verification: not_applicable`. El MCP no reenvía el
  mensaje de ITFlow, así que la pista está en el `phase_id` que se mandó.
- Cuando el llamante no tiene permiso para ver todos los tickets del proyecto, cada fase conserva
  su id y su nombre pero no sus cuentas, igual que ya ocurría con `stats` del proyecto.
- `get_project_status` sigue siendo la vista compacta y no incluye fases.

### Actualización

Igual que cualquier versión: `mcp_deploy.py upgrade --bundle <release>/deploy`. Sin migración y
con reversión disponible.

## 1.0.3 — 2026-12-12

Licencia: AGPL-3.0-or-later · Corrección **recomendada para quien use tareas**.

Las 26 herramientas, los endpoints y los contratos siguen iguales. No hay migración de base de
datos y los clientes conectados no necesitan tocar nada.

### Por qué actualizar

En 1.0.0, 1.0.1 y 1.0.2, **`complete_task` nunca podía confirmar lo que escribía**. ITFlow
responde una lectura con todos los escalares como cadenas —`ticket_reply_ticket_id` llega como
`'9'`, no como `9`— y la verificación los comparaba contra enteros. Así que toda compleción
correcta volvía con `verification: pending` y dos avisos de «ITFlow stored a different value».

Lo que importa no es el aviso: es que **una discrepancia real se leía exactamente igual que una
escritura correcta**. El instrumento que existe para medir no medía. Es la misma clase de defecto
que el arnés de pruebas roto de la ronda 12 del instalador, y la misma clase que ERR-051.

### Cómo se encontró, que es lo más útil de esta versión

Los tres defectos aparecieron **usando el MCP para gestionar su propio desarrollo en ITFlow**:
uno al escribir una migración de 1.5, uno al redactar los paquetes de trabajo, y este al cerrar
las fases. Ninguno lo habría encontrado la batería de pruebas, y dos de ellos existían porque el
doble de pruebas era más indulgente que ITFlow.

Esa es la causa estructural que queda abierta y declarada: el fake guarda los identificadores como
enteros donde ITFlow devuelve cadenas. Mientras eso siga así, hay sitios de la batería que miden
con una regla que no existe en producción.

### Qué trae

| Cambio | Efecto |
|---|---|
| `_as_id` en la verificación de `complete_task` | una compleción correcta vuelve `verified` y sin avisos; una discrepancia real vuelve a distinguirse (ERR-054) |
| Descripciones de `create_work_package` y `update_work_package` | ya no invitan a escribir un `MCP-REF` que el servidor borra (ERR-053) |
| Prueba guardiana de las migraciones | una migración con un trigger o un `;` dentro de un literal falla nombrando el fichero, en vez de 340 pruebas en cascada (ERR-052) |

### Lo que no cambia, y por qué

El borrado silencioso de una referencia escrita por el llamante se queda igual. El arquitecto
había recomendado añadir un aviso tras tropezar dos veces con el defecto; al medir el costo
retiró la recomendación. El aviso no tiene canal, porque el borrado ocurre dentro de validadores
de pydantic antes de que exista un resultado donde ponerlo. Y rechazar la llamada rompería un
contrato deliberado, con pruebas propias que exigen que una llamada con una referencia del
llamante tenga éxito con el texto limpio.

### Verificación

| Comprobación | Resultado |
|---|---|
| Pruebas | 1083 pasadas, 17 omitidas por ser propias de POSIX |
| `ruff check` y `ruff format --check` | limpios, 87 ficheros |
| `mypy --strict` | 23 ficheros, sin incidencias |
| Regresión de ERR-054 | verificada borrando el arreglo: falla exactamente por este defecto |

## 1.0.2 — 2026-12-12

Licencia: AGPL-3.0-or-later · Corrección **recomendada para cualquier instalación**.

Las 26 herramientas, los endpoints y los contratos siguen iguales. No hay migración de base de
datos y los clientes conectados no necesitan tocar nada.

### Por qué actualizar

En 1.0.0 y 1.0.1, **ningún intento denegado se registraba en la auditoría**. El rechazo funcionaba
—una escritura en modo solo lectura se bloqueaba de verdad— pero no dejaba rastro, y el cliente
recibía un error opaco sin código.

La causa: `C15Runner`, el envoltorio de compatibilidad que está activo en **todos** los despliegues,
no implementaba `audit_refusal`. El envoltorio de herramientas lo llama en sus cuatro caminos de
rechazo, así que cada uno terminaba en `AttributeError`.

Se encontró midiendo en el servidor real, no en una prueba: al comprobar que el modo solo lectura
bloquea una escritura, el bloqueo ocurrió pero la fila de auditoría no apareció.

### Qué cambia

| Capa | Arreglo |
|---|---|
| El defecto | `C15Runner.audit_refusal` delega en el runner envuelto |
| El tipo | `audit_refusal` entra en el protocolo `Runner` y se quitan los cuatro `cast(Any, ...)` que cegaban a mypy |
| La causa de fondo | el fixture de pruebas envuelve con `C15Runner` igual que producción, así que la batería deja de probar un cableado que no se publica |

Esa tercera es la que importa a futuro: las 1079 pruebas construían un `OperationRunner` desnudo.
Al corregirlo salió a la luz que una prueba esperaba 2 peticiones donde producción hace 4, por las
dos sondas de compatibilidad que la batería nunca había visto.

### Qué comprobar después del upgrade

| Comprobación | Esperado |
|---|---|
| `serverInfo.version` | `1.0.2` |
| Una escritura con modo solo lectura activo | error con código `forbidden`, **y** una fila nueva en `audit` con `outcome` de rechazo |
| Herramientas expuestas | 26, las mismas |

---

## 1.0.1 — 2026-12-12

Licencia: AGPL-3.0-or-later · Versión de corrección sobre 1.0.0, instalada el mismo día.

Las **26 herramientas, los endpoints y los contratos son los mismos**. No hay cambio de
comportamiento en ninguna lectura ni escritura, ni migración de base de datos, ni nada que tocar en
los clientes: quien ya esté conectado sigue conectado después del `upgrade`.

### Por qué existe

Al leer datos reales por primera vez, el listado de clientes volvió vacío y nada en la respuesta
decía por qué. La causa era de configuración —el alcance solo admitía el cliente interno 0— pero
destapó dos huecos de **diagnóstico** en el producto, los dos corregidos aquí.

### Qué cambia

- **ERR-049.** Un listado vacío ya se puede diagnosticar, y el listado sigue sin insinuar nada.
  `itflow_health` informa a cada llamante de **su propio** alcance efectivo: `effective_client_ids`,
  la intersección del alcance de su identidad con la allowlist global, y
  `scope_narrowed_to_projects_or_tickets`. El listado permanece **idéntico byte a byte** haya o no
  filas fuera de alcance, porque lo contrario le diría a un ejecutor acotado que existe algo que no
  puede ver. Un primer intento de advertir dentro del propio listado violaba esa garantía y lo
  rechazaron las pruebas compartidas de lectura; queda escrito en S-17 de
  [SECURITY.md](SECURITY.md) para que no vuelva a intentarse.
- **ERR-050.** `itflow_health` separa alcanzable de autorizada. Publica `reads_authorized` aparte de
  `itflow_available`, y advierte cuando **todos** los endpoints comprobados responden `denied`,
  señalando la API key y su caducidad. Antes, una clave inválida o caducada se leía como un ITFlow
  sano, porque un rechazo de ITFlow prueba que ITFlow contesta.

### Qué comprobar después del upgrade

| Comprobación | Esperado |
|---|---|
| `status` del instalador | `health=healthy`, release nueva, `isolation=verified in service namespace` |
| `serverInfo.version` por MCP | `1.0.1` |
| `itflow_health` | `reads_authorized: true` y `effective_client_ids` con su alcance real |
| Herramientas expuestas | 26, las mismas |

El `rollback` a 1.0.0 es seguro: no hay cambio de esquema que deshacer.

---

## 1.0.0 — 2026-12-12

Licencia: AGPL-3.0-or-later · Primera versión instalada y en marcha.

### Qué es

Un servidor MCP que da a Claude Code y Codex acceso acotado y auditado a ITFlow. Lee y, cuando se
habilita explícitamente, escribe a través de la API HTTP de ITFlow, dejando una fila de auditoría
por invocación. Nunca toca la base de datos de ITFlow.

Si no sabe qué es un MCP, o es su primera instalación, empiece por
[GUIA-PASO-A-PASO.md](GUIA-PASO-A-PASO.md).

### Sobre el número de versión

La definición original llamaba «v0.1» a este alcance y reservaba «v1.0» para la estabilización
posterior a v0.2 y v0.3. El owner decidió publicar este alcance como **1.0** porque está completo,
probado e instalado. Lo que la definición ponía en v0.2 (dependencias DAG, operaciones reanudables,
importación de planes con preview/diff) y v0.3 (reportes de portafolio, Windmill y Hermes) **no
está construido** y pasa a 1.1 y 1.2.

### Qué trae

- Las **26 herramientas** del contrato de la sección 5 de la definición, una por una.
- Identidades por cliente con roles `reader`, `executor`, `orchestrator` y `owner`, allowlists de
  cliente y proyecto, y modo `MCP_READ_ONLY`.
- Idempotencia por `operation_id`, relectura de verificación después de cada escritura, y auditoría
  local en SQLite.
- Transportes stdio y Streamable HTTP, el segundo con token Bearer estático por cliente, filtro de
  direcciones de origen, y TLS con el par rotado de forma atómica por generaciones.
- Instalador idempotente con `preflight`, `install`, `upgrade`, `rollback`, `backup`,
  `configure-public-tls` y `uninstall`, más unidad de systemd con aislamiento verificado desde
  dentro del propio proceso.

### Qué no hace, a propósito

- **No aprueba gates humanos.** Ninguna herramienta los aprueba y ningún rol los habilita.
- **No borra, no archiva, no toca finanzas, credenciales ni usuarios**, y no manda correo público.
- **No reintenta una escritura.** Si no se puede confirmar, queda `outcome_unknown` y lo concilia
  una persona, en vez de arriesgar un duplicado.
- **Hermes no es un cliente soportado** (D-24): su cliente MCP valida contra el almacén de
  certificados de Windows y no documenta una variable de confianza por proceso.
- **No se expone a internet**, ni directamente ni a través del proxy de Cloudflare.

### Estado verificado

| | |
|---|---|
| Pruebas | 1075 pasadas, 17 omitidas por ser propias de POSIX |
| Calidad | ruff, formato y `mypy --strict` limpios |
| Defectos | 48 registrados; 47 cerrados y 1 aceptado en [ERROR_LOG.md](ERROR_LOG.md); ninguno llegó a producción |
| Instalación | LXC Debian 13.8 con Python 3.13.5, TLS en LAN, solo lectura |
| Aislamiento | `verified in service namespace`, comprobado dentro del proceso del servicio |
| Red | oyente solo en la IP configurada; 401 sin token; 403 desde origen no permitido con token válido |
| ITFlow | `itflow_health` con los seis endpoints de lectura disponibles |

### Artefactos

| Archivo | SHA-256 |
|---|---|
| `miautrix_itflow_mcp-1.0.0-py3-none-any.whl` | `829e99603c0c9f01eef330c20255b101211eb262cf7408f70b8e9b7408c0bd08` |
| `miautrix_itflow_mcp-1.0.0.tar.gz` | `0da3b4cf0c627d4a77bc89db9b543ae2039c0da9b32808a9e097df8bcb0924b0` |
| `miautrix-itflow-mcp-1.0.0-source.zip` | `1bba4b68a941030981b6ed6f240cbe2c3e690d7674fe03bb48bd42c16493204a` |

Los tres están en `dist/release/`, fuera de git, con su `SHA256SUMS`. Verifique
con `sha256sum -c SHA256SUMS` antes de instalar. El bundle de despliegue se arma aparte con
`deploy/assemble-release.sh`, que incluye su propio `SHA256SUMS` de 39 archivos y un archivo
`TARGET` con la versión de Python y la arquitectura previstas.

### Avisos de instalación

- **Fije `MCP_DB_PATH` antes de `install`.** Moverlo después deja la base sin preparar (ERR-037).
- **Use `configure-public-tls`, no `set-network`,** para pasar a LAN con TLS.
- **Ejecute `status` después de cada `upgrade`.**
- **Haga snapshot en Proxmox** antes de instalar, actualizar o volver atrás.

### Pendiente

- Las pruebas de aceptación A01–A18 las ejecuta el owner, con [UAT-CHECKLIST.md](UAT-CHECKLIST.md).
- El respaldo de ITFlow confirmado antes de habilitar cualquier escritura.
- Los smoke tests con Claude Code y Codex usando sus tokens.
- El rollback probado en el LXC del owner; en laboratorio son 20 ciclos verificados.

---

## 0.1.0.dev0 — 2026-12-12

Primer paquete completo, nunca instalado; sustituido el mismo día por 1.0.0. El alcance funcional
es el mismo: la diferencia es que 1.0.0 se instaló, se midió en el servidor real y corrigió los dos
defectos que esa instalación encontró (ERR-042 y ERR-043).

### Cómo se construyó

Cada grupo de trabajo pasó por un autor y por al menos una revisión independiente que repetía las
mediciones en vez de creerlas, en una distro desechable. El instalador necesitó doce rondas.

Vale la pena saber qué clase de defectos aparecieron, porque explica por qué se invirtió tanto: un
instalador privilegiado que administraba el árbol TLS dentro de un directorio escribible por la
cuenta del servicio (ERR-033); un `start` repetido que detenía un servicio sano (ERR-034); una
reversión que podaba la generación TLS que acababa de restaurar, con el daño invisible hasta el
siguiente reinicio (ERR-039); y un arnés de pruebas que aceptaba una aserción fallida, es decir, un
instrumento de medición roto (ronda 12).
