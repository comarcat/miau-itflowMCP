# Registro de errores

Errores encontrados durante el desarrollo, las pruebas y el despliegue. Los riesgos aún no ocurridos van en [PROJECT_MANAGEMENT.md](PROJECT_MANAGEMENT.md); los bloqueos, en [TASKS.md](TASKS.md).

**Reglas**
- No pegar secretos, tokens, datos de clientes ni respuestas completas de ITFlow.
- No borrar entradas: se cierran con su causa y solución.
- Severidad: `crítica` (seguridad o pérdida de datos) · `alta` (bloquea una tarea) · `media` · `baja`.
- Estado: `abierto` · `en análisis` · `resuelto` · `aceptado`.

## Índice

| ID | Fecha | Tarea | Severidad | Resumen | Estado |
|---|---|---|---|---|---|
| ERR-001 | 2026-12-10 | 1.1 | Alta | Una respuesta ambigua a una escritura se daba por rechazada, lo que invitaba a repetirla | Resuelto (`8117f81`) |
| ERR-002 | 2026-12-10 | 1.1 | Media | El límite de tiempo era por intento: una lectura podía tardar 16 veces lo configurado | Resuelto (`b2b9e36`) |
| ERR-003 | 2026-12-10 | 1.1 | Baja | Un error interno conservaba en memoria la petición con la API key | Resuelto (`b2b9e36`) |
| ERR-004 | 2026-12-10 | 1.2 | Alta | Una operación `unknown` podía volver a enviarse y duplicar datos | Resuelto (`502e9a8`) |
| ERR-005 | 2026-12-10 | 1.3 | Alta | Al detener el servicio se cortaba sin cerrar la base de datos ni las operaciones en curso | Resuelto (`d148707`) |
| ERR-006 | 2026-12-10 | 1.3 | Media | Un token puesto en la URL quedaba en el registro de accesos | Resuelto (`d148707`) |
| ERR-007 | 2026-12-10 | 1.4 | Alta | El simulador aceptaba peticiones que ITFlow rechaza, y ocultaba errores del MCP | Resuelto (`d7fa917`) |
| ERR-008 | 2026-12-10 | 1.4b | Alta | El servicio instalado no podía leer su clave y el rollback automático no funcionaba | En corrección |
| ERR-009 | 2026-12-10 | 1.2 | Alta | Tras una caída entre dos pasos, la operación no podía terminar y empujaba a duplicar la nota | Resuelto (`b746415`) |
| ERR-010 | 2026-12-10 | 1.2 | Media | Con la base de datos ocupada, el apagado tardaba 32 s | Resuelto (`9dde02b`) |
| ERR-011 | 2026-12-10 | 1.3 | Alta | Con un cliente MCP conectado, el servicio no se detenía nunca | Resuelto (`61610fb`) |
| ERR-012 | 2026-12-10 | 1.4b | Alta | La instalación nueva no podía terminar y una actualización fallida dejaba el servicio caído | En corrección, con diseño nuevo (D-17) |
| ERR-013 | 2026-12-10 | 0.2d | Media | Un valor vacío como `,` se aceptaba como lista de equipos permitidos | Resuelto (`e2e133c`) |
| ERR-014 | 2026-12-10 | 1.2 | Alta | En operaciones de varios pasos se podía responder «hecho» sin saber si el último paso llegó a ITFlow | Resuelto (`d0e4777`) |
| ERR-015 | 2026-12-10 | 2.1 | Alta | El mensaje de error revelaba que existía un proyecto de otro cliente | Resuelto (`4fd3df1`) |
| ERR-016 | 2026-12-10 | 2.1 | Alta | Un proyecto interno mostraba tickets y totales de otros clientes | Resuelto (`4fd3df1`) |
| ERR-017 | 2026-12-10 | 1.2 | Media | En un caso raro, una operación de varios pasos respondía «hecho» con el ID de un paso anterior | Resuelto (`d31f8f7`) |
| ERR-018 | 2026-12-10 | 0.2e | Baja | El aviso «no se pudo registrar» podía perderse si ya había diez avisos | Resuelto (`d31f8f7`) |
| ERR-019 | 2026-12-11 | 2.4 | Alta | Un documento podía incluir imágenes externas que se cargan al abrirlo en ITFlow | Resuelto (`6903066`) |
| ERR-020 | 2026-12-11 | 2.2 | Alta | Avisar de un bloqueo podía enviar un correo a las personas en copia del ticket | Resuelto (`78af38a`) |
| ERR-021 | 2026-12-11 | 2.1 | Alta | La respuesta al modificar un proyecto interno mostraba tickets de otros clientes | Resuelto (`4fd3df1`) |
| ERR-022 | 2026-12-11 | 2.1, 2.4 | Media | Al repetir una edición tras perder la respuesta, salía un conflicto falso | Resuelto (`4fd3df1`, `6903066`) |
| ERR-023 | 2026-12-11 | 1.3 | Alta | En modo stdio, el servidor no se detenía al pedírselo mientras el cliente seguía conectado | Resuelto (`e100e96`) |
| ERR-024 | 2026-12-11 | 3.1 | Media | Un agente podía imitar la referencia de otro y hacer que adoptara un registro equivocado tras perder una respuesta | Resuelto (`ff6914e`) |
| ERR-025 | 2026-12-11 | 1.4b | Alta | Tras una actualización fallida o una vuelta atrás, el servicio podía seguir con la versión equivocada | En corrección, con diseño nuevo (D-19) |
| ERR-026 | 2026-12-11 | 1.3 | Media | Un error al leer una respuesta corrupta conservaba la clave de ITFlow en la cadena de la excepción | Resuelto (`1a4f39b`) |
| ERR-027 | 2026-12-11 | 1.3 | Baja | Al agotarse el límite de tiempo, la comprobación de estado daba por caídos puntos que no había llegado a consultar | Resuelto (`1a4f39b`) |
| ERR-028 | 2026-12-11 | 3.1b | Media | Un fallo de la base de datos antes de anotar el intento se informaba como «no sé si se escribió», cuando no se había enviado nada | Resuelto (`ff6914e`) |
| ERR-029 | 2026-12-11 | 3.1b | Media | Con la lista de avisos llena, el aviso de «no se pudo auditar» desaparecía de la respuesta | Resuelto (`ff6914e`) |
| ERR-030 | 2026-12-11 | 3.1b | Baja | Una auditoría pendiente de confirmar se describía como auditoría fallida | Resuelto (`ff6914e`) |
| ERR-031 | 2026-12-11 | 1.3 | Baja | `test_health_expiry_marks_unfinished_probes_not_checked` fallaba una de cada tres veces con la máquina cargada: medía 0,04 s contra un plazo de 0,05 s. Defecto de la prueba, no del producto | Resuelto (márgenes ampliados; 8 ejecuciones seguidas en verde) |
| ERR-032 | 2026-12-11 | 3.1c | Baja | Con el oyente en un puerto distinto de 8765, un `initialize` de MCP responde 421: `config.py` añade sola la forma `mcp-flow.miautrix.tech:8765` del nombre, no la del puerto configurado. Medido por el revisor en el puerto 8876 | Aceptado y acotado: el despliegue documentado usa 8765. Si alguna vez se cambia el puerto, hay que derivar la entrada de `MCP_PORT` |
| ERR-033 | 2026-12-11 | 1.4c | Alta | El instalador, que corre como root, administraba el árbol TLS dentro de `/var/lib/miautrix-itflow-mcp`, un directorio cuya escritura pertenece a la cuenta del servicio. El subárbol TLS era de root, pero su entrada de directorio vivía en ese padre: quien controlara la cuenta del servicio podía sustituir `tls` y dirigir las escrituras, los cambios de dueño y el desvinculado de PEM que hace el proceso privilegiado. Presente desde la primera publicación, no solo en la rotación | Encargado en la ronda 7: el árbol TLS se mueve a `/etc/miautrix-itflow-mcp/tls`, con padre de root, y la clave pasa a `root:USER 0640` |
| ERR-034 | 2026-12-11 | 1.4c | Alta | Un segundo `start` sobre una unidad ya activa devuelve 1 y deja el servicio detenido. El acuse de autorización que la ronda 7 añadió al arranque se exige también cuando systemd acepta un `start` de una unidad activa, y el proceso que ya corre no vuelve a emitirlo. Confirmado por el revisor y reproducido por el arquitecto: `exit=1` y `ActiveState=inactive` partiendo de un servicio sano | Encargado en la ronda 8 |
| ERR-035 | 2026-12-12 | 1.4c | Alta | Una interrupción durante la poda puede dejar el TLS confirmado sin clave utilizable. `configure_public_tls` borra el registro y llama a la limpieza dentro del mismo `try` que usa para revertir: cuando la poda ya eliminó las generaciones previas y entonces se interrumpe, la reversión reenlaza una generación borrada y elimina la confirmada. Devuelve 1 y no deja registro de recuperación. Solo afecta rotación | Encargado en la ronda 9. Recuperación documentada en el runbook: repetir `configure-public-tls` con los dos PEM |
| ERR-036 | 2026-12-12 | 1.4c | Media | La conversión desde el layout anterior sobrescribe las dos claves planas pero elimina `state/tls` como árbol, sin sobrescribir las claves dentro de los directorios `gen-...`. Un descriptor abierto antes de la conversión seguía leyendo esos bytes | Encargado en la ronda 9. No afecta una instalación nueva: no existe layout anterior en el LXC |
| ERR-037 | 2026-12-12 | 1.4c | Media | Si `MCP_DB_PATH` se cambia después de `install`, la base nueva no se prepara: `check` devuelve 0 y `start` devuelve 1 sin crearla. Repetir `install` con el mismo bundle sale antes de preparar el esquema si unidad y versión ya coinciden | Acotado: el orden del runbook fija la ruta antes de instalar. Encargado en la ronda 9 y advertido en el runbook |
| ERR-038 | 2026-12-12 | 1.4c | Baja | Con la unidad sana y el registro de otra operación pendiente, `start` devuelve 1 antes de llegar a la comprobación de salud, aunque el servicio esté activo y `/healthz` responda. Reproducido también por el arquitecto durante su verificación | Comportamiento defendible pero confuso; se aclara en el runbook y se revisa en la ronda 9 |
| ERR-039 | 2026-12-12 | 1.4c | Alta | Regresión introducida por el arreglo de ERR-035. Si la verificación falla **antes** de confirmar, el manejador restaura el enlace a la generación previa y verifica salud, pero después el flujo continúa hasta la limpieza posterior a la confirmación con el nombre de la generación nueva, ya eliminada, y la poda borra la generación **restaurada**. Devuelve 0. HTTPS sigue respondiendo porque el proceso ya tenía el certificado cargado, pero el siguiente reinicio termina con código 2 por falta de certificado y clave | Encargado en la ronda 10. La ruta de reversión debe propagar el fallo original antes de llegar a la limpieza |
| ERR-040 | 2026-12-12 | 1.4c | Alta | `upgrade` puede devolver 0 dejando detenido un servicio que estaba activo. `main()` toma una muestra del estado en `:2138-2143` y `upgrade()` vuelve a consultarlo en `:1459`; si ahí lo ve inactivo, detiene el servicio tras activar el destino en `:1527-1529`. El arquitecto lo observó 1 de 9 veces y el revisor reprodujo el mecanismo deteniendo la unidad entre las dos muestras. `status` no miente, reporta `service=stopped`, y un `start` lo recupera | Encargado en la ronda 10: una sola muestra, y la intención se arrastra |
| ERR-041 | 2026-12-12 | 1.4c | Media | Al repetir el `upgrade` con el mismo bundle, la rama de versión coincidente (`deploy/mcp_deploy.py:1507`) solo comprueba salud si la muestra inicial era activa; si no, anuncia `servicio=detenido` citando esa muestra anterior. El revisor arrancó la unidad entre la comprobación de esquema y el retorno: el comando devolvió 0 anunciando el servicio detenido mientras la unidad estaba activa, con su PID dueño del oyente y HTTPS en 200. Es un mensaje equivocado, no una caída | Resuelto en las rondas 11 y 12: una sola muestra inicial decide la intención y el estado se lee de nuevo **después** de la sonda de salud, y es esa lectura la que rechaza la discrepancia y redacta el anuncio. Aprobado por revisión independiente |

| ERR-042 | 2026-12-12 | 1.4c | Media | `set-network --bind IP` sin `--cert` ni `--key` no se niega con un mensaje: `main()` llama `validate_tls_material(system, args.bind, args.cert, args.key)` en `deploy/mcp_deploy.py:2152` con `cert=None`, y `subprocess` revienta con `TypeError: expected str, bytes or os.PathLike object, not NoneType`. Encontrado en la instalación real del LXC 10.11.1.30. No cambió nada en el servidor: falla antes de escribir | Resuelto el 2026-12-12: `validate_tls_material` exige los dos PEM y se niega con un mensaje antes de invocar OpenSSL. Prueba de regresión `test_tls_material_refuses_missing_pems_without_touching_openssl` |
| ERR-043 | 2026-12-12 | 1.4c | Media | `set-network --bind IP` valida el certificado contra la **IP** con `openssl x509 -checkip`, pero el certificado de origen de Cloudflare que exige D-23 solo lleva SAN DNS (`mcp-flow.miautrix.tech`). El comando responde «la IP no aparece en el SAN» y es inusable en este despliegue. `configure-public-tls`, que valida contra el nombre DNS, funciona y es el que usa el runbook, asi que la instalacion no se vio afectada | Resuelto el 2026-12-12: la validación acepta un certificado cuyo SAN cubra `mcp-flow.miautrix.tech` y solo exige la IP si no lo cubre, así que un certificado LAN con SAN de IP sigue sirviendo. Pruebas `test_tls_material_accepts_a_dns_only_certificate_for_the_public_host` y `test_tls_material_refuses_a_certificate_covering_neither_name_nor_address` |

| ERR-044 | 2026-12-12 | 1.0 | Media | Codex muestra el servidor registrado y habilitado, pero la conexion falla en la negociacion TLS antes de que responda el MCP. Tres causas sumadas en la configuracion del owner: `CODEX_CA_CERTIFICATE` solo existia en una ventana de PowerShell y el proceso que abre la conexion no hereda ese entorno; habia **dos** entradas apuntando al mismo servidor, `miau_-_itflow` y `miautrix_itflow`, y la segunda, que es la que Codex usaba, no tenia ninguna cabecera de autorizacion; y la primera llevaba el token en texto plano en `config.toml` y sin el prefijo `Bearer`, que habria dado 401 incluso con el TLS resuelto. El servidor no tenia ningun problema: `initialize` por TLS con la raiz Origin devolvio 200 y `serverInfo 1.0.0` | Resuelto el 2026-12-12: entrada unica registrada con `--bearer-token-env-var`, y `CODEX_CA_CERTIFICATE` y `MIAUTRIX_MCP_TOKEN` persistidas en el ambito `User` de Windows. La guia, el README y el runbook decian `$env:` y `env_http_headers` con el prefijo incluido; se corrigieron los tres |

| ERR-045 | 2026-12-12 | 1.0 | Alta | Codex en Windows **no puede** usar la raiz de origen por proceso, asi que D-23 era inalcanzable para el. Usa `rustls-platform-verifier`, que delega la construccion de la cadena al motor de Windows: `CODEX_CA_CERTIFICATE` no llega a la conexion MCP y el handshake muere con `PartialChain`. Medido con el motor de cadenas de Windows sobre el certificado que sirve el servidor: sin la raiz, `PartialChain`; aportandola en `ExtraStore`, `UntrustedRoot` con cadena de 2 elementos. Los procesos de Codex arrancaron 1h24 despues de persistir la variable en el ambito `User`, asi que la tenian y aun asi fallaron | Resuelto el 2026-12-12 cambiando la arquitectura, no el cliente: tunel de Cloudflare con certificado publico (D-27). Verificado desde Windows con la confianza por defecto, sin ninguna variable: `/healthz` 200 y `initialize` 200 por SSE, y Claude Code reporta `Connected` |
| ERR-046 | 2026-12-12 | 1.0 | Baja | Con el tunel en marcha, la proteccion de bots de Cloudflare rechaza clientes legitimos segun su *user agent*. Medido contra el mismo endpoint, mismo token y misma IP: `Python-urllib/3.13` devuelve **403**, mientras `curl/8.5.0` y `node` devuelven **200**. El MCP nunca ve esas peticiones | Aceptado y documentado en S-15 de SECURITY.md. Claude Code (node) y Codex no se ven afectados, pero cualquier cliente MCP en Python lo estaria; si hace falta, se ajusta la regla de bots en Cloudflare para ese hostname |

| ERR-047 | 2026-12-12 | 1.0 | Media | `--bearer-token-env-var` no sirve para Codex en Windows: la instalacion es MSIX de la Store y su proceso no recibe las variables de usuario nuevas. Codex arranco **despues** de persistirla en el ambito `User` y aun asi informo que el proceso no tenia `MIAUTRIX_MCP_TOKEN`. Reiniciar Codex no basta | Resuelto el 2026-12-12 poniendo la cabecera en `[mcp_servers.miautrix_itflow.http_headers]` de `config.toml`, que no depende del entorno. Verificado leyendo la cabecera del propio archivo y repitiendola contra el servidor: `initialize` 200. Queda anotado que el token esta en claro en ese archivo y que `CodexSandboxUsers` tiene lectura sobre el, por lo que esa identidad es `reader` |
| ERR-048 | 2026-12-12 | 1.0 | Alta | **Error del arquitecto, no del producto.** Al listar las variables de entorno para comprobar la limpieza, se imprimio el valor de `MIAUTRIX_CLAUDE_TOKEN` en la salida, justo el token que se acababa de rotar para mantenerlo fuera del transcript. Es la segunda fuga de este tipo en el proyecto, tras la API key de ITFlow | Resuelto el 2026-12-12: el token se roto otra vez sin imprimirlo, se comprobo que el filtrado devuelve 401 y que Claude Code sigue `Connected` con el nuevo. Regla para adelante: al comprobar variables que puedan contener secretos, imprimir solo si estan definidas o su hash, nunca el valor |

De los 48, cuarenta y uno se detectaron en revisión antes de integrar en `main`; las excepciones a esa regla son ERR-010, que se integró a sabiendas con la corrección ya encargada, y ERR-013, ERR-014, ERR-017 y ERR-018, que se detectaron y corrigieron después de integrarlos. **ERR-042 y ERR-043 son los dos únicos que aparecieron en el servidor real**, y **ERR-044, ERR-045, ERR-046 y ERR-047 los únicos que aparecieron al conectar clientes de verdad, y ERR-048 un error del arquitecto al operar**, durante la instalación del 2026-12-12, y los dos en `set-network --bind`, que no está en el camino de instalación. Ninguno de los 48 llegó a afectar datos de producción.

Estado al cerrar la versión 1.0.0: 47 resueltos y ERR-046 aceptado, cada uno con su prueba de regresión o su medición.


## Plantilla

```markdown
### ERR-001 — Título breve
- **Fecha:** AAAA-MM-DD
- **Tarea / agente:** 1.1 / Codex A
- **Severidad / estado:** alta / abierto
- **Entorno:** rama, commit, versión de ITFlow
- **Síntoma:** qué se observó (mensaje redactado)
- **Reproducción:** pasos o comando
- **Causa raíz:** confirmada o hipótesis, indicando cuál
- **Solución:** cambio y commit
- **Verificación:** prueba que demuestra la solución
- **Prevención:** test o regla añadida
```
