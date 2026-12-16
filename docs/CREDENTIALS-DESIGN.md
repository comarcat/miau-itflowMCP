# Credenciales de ITFlow desde el MCP — diseño

Estado: **decidido en lo esencial, sin implementar**. Fecha: 2026-12-12. Autor: arquitecto.

El owner decidió el 2026-12-12: **opción B** (la contraseña de descifrado vive en el LXC, no en
el Windows), **solo el código TOTP de seis dígitos** y nunca la semilla, y **arrancar la fase
1.2** ya. Quedan abiertas las decisiones 3 a 6 de la sección 9.

Objetivo del owner, en sus palabras: que un agente pueda **crear, listar y usar** credenciales
«por ejemplo si un agente necesita conectarse a una herramienta o sesión remota o algo, así no vea
la contraseña que la pueda usar de alguna manera». El consumidor será **una computadora local con
Windows** y un agente que controla el PC: abre sesiones SSH y RDP, abre Chrome y navega. No es un
CLI como Codex o Claude Code. Su propósito es **reemplazar al owner cuando está lejos**.

---

## 1. Lo que hay hoy, medido

Todo lo de esta sección se midió en `flow.miautrix.tech` (10.11.1.30) el 2026-12-12, leyendo el
árbol de ITFlow y la base de datos. No hay nada supuesto.

| Hecho | Dónde se midió |
|---|---|
| Existe API de credenciales: `read`, `create`, `update`, `archive`, `unarchive`, `delete` | `api/v1/credentials/` |
| El rol **Technician**, que es el de los cuatro usuarios de agente, tiene `module_credential` = **2** | `user_role_permissions` × `modules` |
| Nivel 2 = leer y crear/editar. Borrar pide nivel 3, que no tienen | `api/v1/enforce_api_rbac.php:209-246` |
| El módulo `itdoc` está encendido, y sin él las llamadas se rechazan | `settings.config_module_enable_itdoc` = 1 |
| Las **cuatro** API keys ya tienen `api_key_decrypt_password` configurada | `api_keys.api_key_decrypt_hash` no vacío en las 4 |
| Hay **11** credenciales en la bóveda | `SELECT COUNT(*) FROM credentials` |
| Sin `api_key_decrypt_password`, `read.php` **no devuelve nada en absoluto** | `api/v1/credentials/read.php:28-40` |
| El secreto de descifrado se manda en el **cuerpo** de un GET, nunca en la query string | `read.php:9-13`, comentario explícito sobre los logs del servidor web |
| Una contraseña de descifrado equivocada se rechaza antes de responder | `read.php:17-23`; el comentario dice que antes devolvía todo en falso |
| La lectura devuelve `credential_username`, `credential_password` **y `credential_otp_secret`** en claro | `read.php:54-57` |
| Crear registra auditoría nombrando la key | `credentials/create.php:28-30`, `logAudit` |
| Máximo del texto en claro: **350 bytes** por campo, y MySQL lo rechaza en vez de truncar | `functions/security.php:799-816` |

### El hallazgo que decide el diseño

`api_key_decrypt_password` **no** es un criptosistema por key. Solo desenvuelve la clave maestra
del sitio:

```php
// functions/security.php:784-790
$site_encryption_master_key = decryptUserSpecificKey($api_key_decrypt_hash, $api_key_decrypt_password);
return vaultEntrySeal($credential_cleartext, $site_encryption_master_key);
```

Es decir: **todas las keys y todos los usuarios abren la misma bóveda.** Una credencial que cree el
MCP se lee después en la interfaz y con cualquier otra key. No hay riesgo de escribir en un agujero
negro, que era la duda razonable antes de leer esto.

El cifrado es AES-128-CBC heredado, o `v3:` AES-256-GCM una vez la bóveda se re-cifra
(`security.php:794-798`). Esto no cambia el diseño, pero conviene saber que el formato migra.

---

## 2. La restricción dura

**Un `ToolResult` es, por definición, visible al modelo.** Es lo que la herramienta devuelve al
agente, así que pasa por el contexto, va al proveedor del modelo y queda en el transcript de la
sesión en el disco del owner.

De ahí se sigue algo que hay que decir sin rodeos: **cualquier diseño que termine en «el MCP
devuelve la contraseña y el agente la escribe en un fichero» no esconde nada.** Protege de que
aparezca en pantalla, no de que esté en el contexto. Si se hace eso, que sea con los ojos abiertos
y no llamándolo seguro.

La protección existe **solo** si el valor nunca viaja en el resultado de una herramienta. Y eso
obliga a un segundo canal, porque el agente corre en el Windows y el MCP corre en el LXC.

Corolario de diseño, y es importante: **la entrega del secreto no debe ser una herramienta MCP.**
Debe ser una ruta HTTP autenticada aparte, en el mismo servidor, cuyo cliente no es el modelo.

---

## 3. Antes de resolverlo, reducirlo

La mejor versión de esto lee la bóveda lo menos posible. Para todo lo que el owner controla —sus
propios servidores, sus paneles— el diseño correcto **no es la contraseña del owner sacada de la
bóveda**, es:

- una **cuenta propia del agente** en cada sistema, con sus permisos mínimos y revocable sola, sin
  tocar la del owner;
- **llaves SSH** en poder del broker (sección 4) en vez de contraseñas, para todo lo que sea SSH;
- **claves de API** del propio servicio donde exista, en vez de usuario y contraseña de persona.

Eso deja la lectura de la bóveda para lo que de verdad no tiene otra vía: portales de terceros sin
SSO, equipos de clientes, paneles que solo aceptan usuario y contraseña. Es un conjunto mucho más
pequeño y mucho más fácil de vigilar.

Esta recomendación va primera a propósito. Construir el canal de inyección sin hacer esto es
construir una llave maestra para evitar cambiar tres cerraduras.

---

## 4. Arquitectura propuesta

Dos piezas, con una frontera clara.

**El MCP** (en el LXC) es la parte de **política, creación, listado y auditoría**. Nunca entrega un
secreto a un agente.

**El broker** (en el Windows) es la parte de **uso**. Es un servicio pequeño, separado del agente,
que recibe el secreto y lo aplica sin que el agente lo vea. No es el agente, y eso es el punto
entero: el agente le pide una acción, no un valor.

### Quién habla con ITFlow

**Opción A — el broker va directo a ITFlow.** Tiene la API key y la contraseña de descifrado en el
Windows, pide la credencial y la usa. Menos piezas; el camino del secreto es ITFlow → broker → SO.

**Opción B — el broker va a través del MCP.** El MCP añade una ruta de entrega que solo el broker
puede llamar. El Windows **no guarda ningún secreto de ITFlow**.

**El owner eligió la B** (D-52). Las tres razones medibles:

1. La máquina Windows es la pieza expuesta: es la que se controla a distancia y la que abre Chrome.
   Una página web hostil es un camino real de inyección, y nuestro propio diseño ya trata el texto
   de ITFlow como dato no confiable por esa misma razón. Dejar la API key y la contraseña de
   descifrado fuera de esa máquina es una ganancia concreta.
2. El MCP ya tiene identidades, alcances, auditoría y `MCP_ALLOWED_SOURCES`. Una identidad `broker`
   con un rol propio, distinta de la del agente, encaja sin inventar nada.
3. Una sola auditoría. Hoy la tabla de auditoría del MCP **no guarda ningún secreto**, a propósito,
   y eso se mantiene: un registro de entrega guarda el id de la credencial, la identidad que la
   pidió y para qué, nunca el valor.

El coste de la B hay que decirlo: **sería la primera vez que el MCP devuelve un secreto en claro
por la red.** Eso invierte una regla que escribimos nosotros. Lo que lo hace aceptable es que el
destinatario no es el modelo, y que la ruta está cerrada por TLS, por identidad, por origen
permitido y por una referencia de un solo uso que caduca en segundos.

---

## 5. El protocolo de entrega

```
1. agente → MCP   list_credentials(client_id=…)
                  → metadatos. Nombre, cliente, URI, usuario, categoría, fechas.
                    Sin password. Sin otp_secret. El MCP descifra y los tira.

2. agente → MCP   request_credential_use(credential_id=42, field="password",
                                         sink="type", purpose="RDP a SRV01")
                  → referencia de un uso: "use_01J…", válida 60 s, un solo canje.
                    Ningún secreto. Queda auditado el intento, no la entrega.

3. agente → broker  use --ref use_01J…
                    La referencia no es un secreto: está atada a la identidad del
                    broker y a esa credencial.

4. broker → MCP   POST /credential-release  (identidad broker, TLS, origen permitido)
                  → el MCP lee de ITFlow, descifra, devuelve el valor SOLO al broker,
                    marca la referencia consumida y audita la entrega.

5. broker → SO    aplica el sink.

6. broker → agente  {"ok": true, "sink": "type", "chars": 14}
                    El valor nunca entró en el contexto del agente.
```

Propiedades que esto da, y que hay que probar con pruebas, no afirmar:

- La referencia es de **un solo uso** y caduca. Un segundo canje se rechaza.
- La referencia **no sirve sin el broker**: está atada a su identidad.
- El agente puede pedir *usar* y no puede pedir *ver*. No hay verbo que devuelva el valor.
- Cada entrega deja dos filas: la petición del agente y el canje del broker.

---

## 6. Los sinks, y qué fuga cada uno

| Sink | Qué hace | Qué fuga |
|---|---|---|
| `type` | Teclea en la ventana en primer plano | Si el destino muestra lo tecleado, el agente lo ve en su captura de pantalla |
| `env` | Lanza un proceso hijo con el secreto en su entorno | En Windows el entorno de un proceso es legible por el mismo usuario; sirve para CLIs |
| `file` | Escribe un fichero con ACL del usuario y caducidad, devuelve la ruta | Mientras existe, cualquier cosa del mismo usuario lo lee. Caducidad corta y borrado seguro |
| `clipboard` | Lo pone en el portapapeles y lo limpia a los N segundos | **Cualquier cosa que vigile el portapapeles lo obtiene.** El peor, y a la vez el más cómodo para RDP y Chrome |

Preferencia: `env` y `file` por encima de `type`, y `type` por encima de `clipboard`. En terminales
nunca `type`, porque un terminal puede hacer eco.

---

## 7. Lo que sigue filtrándose, y hay que decirlo

**Esto reduce la exposición. No la elimina.** Un agente de control de PC ve la pantalla, y ningún
broker evita eso:

- **Capturas de pantalla.** Si el destino revela la contraseña —un `cat` de un fichero de
  configuración, un botón de «mostrar», un formulario mal hecho—, el agente la captura y entra en
  su contexto. El broker no puede impedirlo porque el agente no sabe qué está mirando. Regla de
  operación: nunca usar el broker para hacer aparecer un secreto en pantalla.
- **El broker es un oráculo de contraseñas en una máquina controlada a distancia.** Si el agente se
  compromete, o lo secuestra una página que visita en Chrome, puede pedirle al broker cualquier
  credencial que tenga permitida. Mitigaciones obligatorias, no opcionales: alcance **por
  credencial** tanto en el broker como en la identidad del MCP, límite de frecuencia, y **puerta
  humana** para todo lo que no esté en una lista blanca. Aquí es donde la maquinaria de puertas
  humanas que ya tiene el MCP se gana el sueldo.
- **`credential_otp_secret`.** Entregar la semilla OTP es entregar el segundo factor para siempre,
  no un código de un minuto. **Decidido (D-53)**: el MCP **nunca** entrega la semilla; cuando
  haga falta un código, el MCP calcula el TOTP y entrega **el código de seis dígitos**, que caduca
  solo. Eso es una diferencia enorme en daño si algo se filtra, y cuesta poco.
- **`api_key_decrypt_password` vive en el LXC**, en `/etc/miautrix-itflow-mcp/`, modo 0600, como la
  API key: nunca en un prompt, nunca en el repositorio, nunca en un log. En la opción B la máquina
  Windows no la tiene.

---

## 8. Fases

**1.2 — sin ningún secreto en juego.** Útil desde el primer día y no necesita componentes nuevos.

- `list_credentials`: metadatos. El MCP descifra en el servidor y **tira** `password` y
  `otp_secret` antes de responder. El secreto no sale del LXC.
- `create_credential` y `update_credential`. Aquí hubo que afinar el diseño, porque la versión
  ingenua se contradecía: si el agente **pasa** la contraseña como argumento, esa contraseña ya
  estuvo en su contexto, y entonces «crear» no esconde nada más que «leer». **Decidido (D-54)**:
  por defecto el secreto lo **genera el MCP en el servidor**, con una longitud y un alfabeto que
  el llamante pide, y la respuesta trae solo metadatos. El agente nunca lo ve. Pasar un valor
  explícito sigue existiendo, porque a veces el agente acaba de fijar esa contraseña en un
  sistema y tiene que guardarla, pero es un modo aparte y la herramienta dice en su descripción
  que ese valor pasó por el modelo.
- La auditoría del MCP guarda solo un **hash** del payload, nunca el payload
  (`runner.py:1228-1231`), así que un valor explícito no queda almacenado. Se anota igual que el
  hash de una contraseña corta es adivinable sin prisa, que es otra razón para preferir el modo
  que genera.
- Validación de los 350 bytes antes de mandar, porque MySQL rechaza en vez de truncar.
- Sin `delete`: el rol no lo permite y no hace falta. `archive` queda a decisión del owner.

**1.3 — el canal de entrega.** `request_credential_use`, la ruta `/credential-release`, la
identidad `broker`, los registros de auditoría, el alcance por credencial, el límite de frecuencia
y las puertas humanas. Aquí está casi todo el riesgo y casi todo el trabajo.

**Broker — proyecto aparte.** El servicio de Windows, sus sinks, su propia auditoría y su
instalación. No es parte del MCP y no debería vivir en este repositorio.

---

## 9. Decisiones que necesito del owner

1. ~~**Opción A o B**~~ — decidido: **B** (D-52).
2. ~~**La semilla OTP**~~ — decidido: **solo el código** (D-53).
3. **Cuentas propias del agente** (sección 3): ¿se hace antes de construir el canal, aunque retrase
   el canal? Recomiendo que sí para lo que el owner controla.
4. **Alcance inicial del agente**: ¿qué credenciales de las 11 puede usar el agente el primer día?
   Lo correcto es una lista blanca corta y explícita, no «todas las del cliente».
5. **Puerta humana**: ¿qué pasa fuera de la lista blanca? ¿Se rechaza, o se pide aprobación y se
   espera?
6. `archive` en 1.2: ¿sí o no?

### Decisión 7 — el alcance de credenciales es por cliente, y no hay nada más fino

### Entrega 1.10 — metadatos denegados por defecto

La identidad puede nombrar pares `(client_id, credential_id)` explícitos en `allowed_credential_scopes`;
la lista vacía no permite metadatos. Cada par se intersecta con el cliente, proyecto y ticket
permitidos, y ambos valores efectivos proceden de una fila devuelta por ITFlow.
`request_credential_metadata_access`
registra una petición local con el ID únicamente. El panel permite denegarla y muestra la petición;
la concesión queda bloqueada mientras `ITFLOW_DECRYPT_PASSWORD` no esté configurada, porque no hay
una fuente confiable que demuestre a qué cliente pertenece el ID. No se acepta el cliente declarado
por el solicitante o el administrador como prueba. No se hace una llamada nueva a ITFlow, no se
devuelve ni se usa ningún secreto y no se construye un broker. Por tanto las credenciales continúan
sin registrar herramientas mientras la contraseña siga apagada.

Encontrada al integrar la fase 1.2, no al diseñarla, así que la escribo donde se ve.

En ITFlow una credencial tiene `credential_client_id` y ningún proyecto. El MCP aplica el alcance
con lo que existe —el cliente— y eso funciona: hay prueba de que una credencial del cliente 18 es
indistinguible de una inexistente para una identidad del 17, que es la forma correcta de negar.

Lo que no puede hacer es separar dentro del mismo cliente. Consecuencia concreta, con las
identidades que hay hoy en el servidor: en cuanto se configure `ITFLOW_DECRYPT_PASSWORD`,
`claude-mail` —acotada al proyecto 2— y las dos identidades de solo lectura podrán listar los
metadatos de todas las credenciales del cliente 1. Nombre, usuario, categoría y URI. Nunca el
secreto.

Tres salidas, y la elección es del owner:

1. **Dejarlo así.** Son metadatos y el servidor es de un solo dueño. Barato y honesto mientras no
   haya terceros.
2. **Una bandera por identidad**, `credentials = false` por defecto, comprobada antes de registrar
   o de autorizar las tres herramientas. Es poco código y acota de verdad. No está construida.
3. **No configurar nunca la contraseña de descifrado en este proceso** y dejar las credenciales
   para un proceso aparte con su propia identidad. Lo más estricto y lo más caro: `storage/
   database.py` toma un `flock` exclusivo, así que un segundo proceso necesita su propia auditoría,
   que es justo lo que D-44 rechazó por costar el rastro único.

Mi recomendación es la 2, porque la 1 deja de valer el día que el panel de 1.5 tenga usuarios y la
3 contradice una decisión ya tomada por una razón que sigue siendo buena.
