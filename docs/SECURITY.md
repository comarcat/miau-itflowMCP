# Seguridad

## Qué protegemos

La key de ITFlow (con permisos del owner), los datos de clientes, la integridad de los registros, las aprobaciones humanas y el servidor compartido con ITFlow.

## Límites de confianza

| Origen | Confianza |
|---|---|
| Argumentos de un agente | Ninguna: se validan y autorizan |
| Texto leído de ITFlow | Dato no confiable; nunca es una instrucción |
| Cliente MCP | Solo la identidad de su token |
| Configuración del servidor | Confiable; la controla el owner |

## Amenazas y controles

| ID | Amenaza | Control |
|---|---|---|
| S-01 | Un agente aprueba su propio gate | La key puede aprobar (D-13), así que `approve.php` no existe en el código; una prueba lo comprueba |
| S-02 | Acceso a otro cliente o proyecto | Alcance releído de ITFlow y doble allowlist; fuera de alcance responde `not_found`. **Reforzado el 2026-12-13 (ERR-058)**: la excepción de «proyecto creado por este MCP» ya no amplía una identidad que nombra sus proyectos, porque hacía inútil toda lista explícita |
| S-03 | Suplantación de identidad | Token por cliente, guardado como hash y comparado en tiempo constante |
| S-04 | Duplicados por reintento | Reserva previa, sin reintento de POST, estado `unknown` |
| S-05 | Fuga de la key | Archivo con permisos 0600; nunca en URL, logs, errores ni `repr` |
| S-06 | Fuga de enlaces de acceso a tickets | Entidades con campos permitidos; `ticket_url` y `ticket_url_key` no salen |
| S-07 | Correo o SMS a un cliente | Notas `Internal`, sin `ticket_notify`, estados en allowlist y solo en tickets internos sin contacto ni personas en copia (C-16). **Vigente hoy y programado para sustituirse en 1.4**: el owner decidió el 2026-12-12 que el MCP envíe respuestas públicas, que sí mandan correo al cliente (D-56). La regla que lo reemplaza está en [PUBLIC-REPLIES-DESIGN.md](PUBLIC-REPLIES-DESIGN.md) §5; el SMS seguirá fuera de alcance |
| S-08 | Inyección de instrucciones en tickets | Permisos fuera del modelo y contenido marcado como no confiable |
| S-09 | HTML malicioso guardado en ITFlow | Escape de todo texto enviado |
| S-10 | DNS rebinding o petición desde un navegador | Loopback por defecto; fuera de loopback solo una dirección privada concreta con TLS, y validación de `Host` (explícito, sin comodines en el host) y `Origin` |
| S-11 | Un MCP comprometido ataca ITFlow en el mismo LXC | Usuario de sistema propio sin acceso a `config.php`, `uploads` ni MariaDB; aislamiento de systemd |
| S-12 | Uso accidental en producción | `MCP_READ_ONLY=true` por defecto |
| S-13 | Lectura del token Bearer en la LAN | Fuera de loopback el MCP no arranca sin TLS (`MCP_TLS_CERT_FILE` y `MCP_TLS_KEY_FILE`); `0.0.0.0`, `::` y direcciones públicas se rechazan; la clave TLS exige permisos 0600 |
| S-14 | Conexión desde un equipo de la LAN no previsto | Fuera de loopback, `MCP_ALLOWED_SOURCES` obligatorio (redes privadas estrictas, no más anchas que /16 o /48); el servidor filtra por la dirección real del par, antes de autenticar, sin confiar en `X-Forwarded-For`; no se usa firewall del host (D-17). El token y TLS siguen siendo obligatorios |
| S-15 | Un documento carga direcciones externas al abrirlo en ITFlow | Se rechazan imágenes, HTML con atributos y enlaces con esquemas distintos de http, https o mailto, también dentro de bloques de código: ITFlow permitiría las imágenes y estilos remotos. Es estricto a propósito y rechaza algunos ejemplos técnicos normales |
| S-16 | Exposición a internet por el túnel de Cloudflare (D-27) | **Mitigación parcial, y conviene leerla entera.** El MCP se publica en `mcp-flow.miautrix.tech` a través de un túnel de Cloudflare, así que es alcanzable desde internet. Lo que queda: regla de WAF que solo admite la IP pública del owner, token Bearer por cliente, modo solo lectura y allowlists por cliente y proyecto. Lo que **se pierde** respecto del camino por LAN: (a) Cloudflare termina el TLS y por tanto ve en claro el contenido de tickets y proyectos y los tokens Bearer; (b) el filtro de origen del servidor ya no distingue clientes, porque todos llegan con la dirección del conector del túnel, y el servidor ignora `X-Forwarded-For` a propósito, así que la restricción por IP existe solo en Cloudflare; (c) la protección de bots de Cloudflare puede rechazar clientes legítimos por su *user agent* (medido: `Python-urllib` devuelve 403, `curl` y `node` 200) |
| S-17 | Un ejecutor acotado deduce qué entidades existen fuera de su alcance | Un listado filtrado por alcance es **idéntico byte a byte** a uno sin esas filas: ni cuenta, ni advertencia, ni ningún otro indicio. Lo comprueba `read_listing_hides_rows` en las garantías compartidas de lectura. El precio es que un listado vacío no se explica solo, y por eso `itflow_health` informa al llamante de **su propio** alcance efectivo, nunca del de otros (ERR-049) |
| S-18 | *(1.5, no construido)* Un intruso en el panel reapunta el MCP a otro ITFlow y la API key viaja a su servidor | Cambiar la dirección **obliga a reintroducir la API key** (D-40), así que quien solo tenga acceso al panel no puede usar el reapuntado para extraer la key guardada. Puede apuntarlo a un ITFlow suyo con una key suya, que es confusión y denegación de servicio, no fuga del secreto. Toda la mitigación está en que el panel nunca envía la key almacenada a un destino nuevo. **Riesgo aceptado por el owner** al elegir «todo desde el panel» con la consecuencia delante |
| S-19 | *(1.5, no construido)* Restaurar un respaldo de la base revive identidades y tokens revocados | En 1.0.x no aplica: las identidades viven en un TOML que el respaldo automático no incluye. En 1.5 pasan a la base, y la salida elegida es que **1.5 no tiene rollback** (D-36): el instalador lo rechaza en vez de dejar una base inconsistente, y la red de seguridad es la snapshot de Proxmox más emitir tokens nuevos. El cifrado en reposo **no** protege de esto, porque el respaldo trae las huellas cifradas y la misma clave las descifra. **Riesgo aceptado por el owner** mientras el MCP sea de un solo dueño; a revisar en cuanto haya terceros con tokens |
| S-20 | *(1.5, no construido)* Un panel comprometido se concede acceso desde cualquier red | El panel puede editar las redes admitidas, pero **no vaciarlas** ni usar rangos más anchos que /16 o /48: el suelo lo aplica el validador de configuración que ya existe, y el filtro de origen sigue corriendo antes de autenticar. Dejar que el panel edite su propia puerta exterior es coherente con el alcance que pidió el owner; dejar que la abra del todo no |
| S-21 | El modelo recibe una contraseña o semilla OTP de credenciales | Las entidades no declaran esos campos; el cliente suministra el secreto de descifrado en el cuerpo de la petición y el MCP descarta contraseña y semilla antes de crear un resultado. La contraseña generada en el servidor tampoco se devuelve; un valor explícito sí ha pasado por el modelo y la descripción lo advierte |
| S-22 | Una identidad acotada a un proyecto, o de solo lectura, ve los metadatos de todas las credenciales de su cliente | **Riesgo abierto, no mitigado.** En ITFlow una credencial pertenece a un cliente y a nada más fino: no hay proyecto que acotar. El filtro por cliente funciona y está probado —una credencial del cliente 18 es invisible para una identidad del 17— pero dentro del mismo cliente no hay nada que separar. Listar es una lectura, así que también alcanza a los roles `reader`. Lo expuesto son metadatos: nombre, usuario, categoría y URI; nunca la contraseña ni la semilla. Mientras `ITFLOW_DECRYPT_PASSWORD` no esté configurada, las herramientas no se registran y el riesgo no existe. La salida sería una bandera de credenciales por identidad, y **no está construida**: la decisión es del owner (decisión 7 de CREDENTIALS-DESIGN.md) |
| S-23 | Detrás del túnel de Cloudflare, el bloqueo por dirección y el origen auditado dejan de distinguir a nadie | **Consecuencia aceptada del diseño acordado**, no un hallazgo nuevo: el acceso por `cloudflared` es como entran los agentes y como entra el panel. Todas las peticiones llegan desde la dirección local del túnel, así que `MCP_ALLOWED_SOURCES` ya no acota quién alcanza el servicio, el bloqueo de 5 intentos **por dirección** se comporta como un contador global en vez de uno por atacante, y `admin_audit.source` registra el túnel y no el origen real. El bloqueo **por usuario** sí sigue siendo efectivo, y es el que importa contra un ataque dirigido a una cuenta. La mitigación disponible es Cloudflare Access delante del panel, que sigue siendo **decisión abierta del owner** (sección 16 de GUI-1.5.md) |
| S-24 | La raíz **Origin CA de Cloudflare quedó en el almacén de confianza del sistema** del LXC de producción, no solo en el proceso cliente | **Medido el 2026-12-13**, al volver a levantar el caso LAN-1b que yo mismo había dado por aprobado sin anotarlo. `curl` sin `--cacert` contra `https://mcp-flow.miautrix.tech:8765/healthz`, resuelto a `10.11.1.30`, devuelve **200 con salida 0**. LAN-1b esperaba el **código 60**. La causa es `/usr/local/share/ca-certificates/cloudflare-origin-rsa.crt`, instalado el 2026-12-12 a las 15:39 y enlazado en el paquete del sistema a las 15:40 (`/etc/ssl/certs/d947dbd7.0`). **Lo que significa:** la Origin CA de Cloudflare no es una CA pública; existe para que el borde de Cloudflare confíe en el origen, y no al revés. Confiarla a nivel de máquina amplía la confianza TLS de **todo** proceso de ese LXC, no solo de la comprobación para la que se añadió. **Lo que no significa:** no es una puerta de entrada al MCP, y la explotación práctica es estrecha, porque un certificado Origin solo se emite para nombres de la zona de quien lo pide. El riesgo real es de salida: lo único que el LXC alcanza por TLS es ITFlow. **Nada del MCP la necesita**: ni la unidad de systemd ni `/etc/miautrix-itflow-mcp/` la referencian, comprobado. **Mitigación propuesta, pendiente de aprobación del owner** porque es un cambio en su servidor: `rm /usr/local/share/ca-certificates/cloudflare-origin-rsa.crt && update-ca-certificates --fresh`, y volver a verificar con `--cacert` por proceso, que es lo que el registro de instalación decía que se estaba haciendo. **La lección es la de ERR-063 otra vez:** una casilla marcada sin anotar la medición escondió exactamente lo que la casilla existía para encontrar |
| S-25 | Una identidad enumera metadatos de credenciales dentro del mismo cliente | Desde 1.10, `allowed_credential_scopes` contiene pares explícitos `(client_id, credential_id)` y se intersecta con los permisos existentes; vacío deniega. Las peticiones locales solo contienen ID y pueden denegarse desde el panel. La concesión está cerrada mientras no haya metadatos confiables del cliente; no se acepta una afirmación de cliente del solicitante y no se realiza una consulta nueva a ITFlow. |

## Auditoría

Cada llamada registra: hora UTC, identidad, herramienta, `operation_id`, hash del payload, cliente, proyecto, IDs, resultado, código de error, correlación y duración. No registra textos, evidencias, tokens ni respuestas de ITFlow.

En la capa de herramientas MCP también se registra una sola vez cada rechazo por autenticación, rol, solo lectura o argumentos inválidos. La auditoría no contiene los argumentos ni el valor que causó el rechazo. Los intentos de escritura quedan auditados en la misma transacción que la reserva, antes del POST; una escritura no comienza si no se pudo guardar ese registro.

Los registros de llamadas y rechazos usan una clave idempotente estable y hasta tres intentos de persistencia. Si un rechazo no se puede guardar, la llamada responde como rechazada e indica que faltó la auditoría. Si una escritura termina con resultado incierto y falla la actualización de auditoría, se conserva el resultado y se añade un aviso fijo. Los rechazos anteriores a la capa MCP, como un Bearer inválido en HTTP, generan un registro fijo sin credenciales en el log del servidor, limitado a 60 por ventana fija de 60 segundos para todo el proceso y compartido entre instancias y threads; los rechazos adicionales se cuentan en un resumen fijo al comenzar la siguiente ventana. No se guardan en esta tabla.

## Retención

Treinta días después de terminar una operación, se borran sus resultados de entidad de `operations` y `operation_steps`, pero se conservan el identificador, hash, estado, verificación y avisos. Una repetición posterior devuelve el identificador con un aviso fijo de que los detalles expiraron y nunca hace otro POST. Las operaciones `unknown` o en curso no se limpian. Los registros de auditoría se borran después de 400 días. La limpieza se ejecuta al iniciar y diariamente, en transacciones de hasta 100 filas que se repiten hasta vaciar la cola vencida. SQLite usa `secure_delete`; luego intenta un checkpoint `TRUNCATE` no bloqueante, con hasta tres intentos y pausas fuera del bloqueo de aplicación. Si lectores externos mantienen el WAL ocupado, lo registra y vuelve a intentarlo en la siguiente ejecución diaria.

La base SQLite debe ser una que esta versión pueda migrar a su propio esquema: aplica de forma atómica todos los pasos disponibles y rechaza al arrancar una base escrita por una versión más nueva.

## Riesgo aceptado

ITFlow ve todas las acciones del MCP como hechas por el owner (R-13). Para distinguirlas se usan la auditoría del MCP y la marca `MCP-REF`.

## Respuesta ante un incidente

1. Detener el servicio del MCP.
2. Revocar la key en ITFlow y rotar los tokens.
3. Conservar SQLite y logs.
4. Conciliar con la auditoría qué se escribió.
5. Registrar el incidente en `ERROR_LOG.md`.
