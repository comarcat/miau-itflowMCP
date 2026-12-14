# Plan de gestión del proyecto — Miautrix ITFlow MCP v0.1

Estructura inspirada en PMI/PMBOK. Línea base de alcance: [definición v0.1](Miautrix-ITFlow-MCP-Project-v0.1.md) (2026-12-08).

| | |
|---|---|
| Owner / sponsor | Cristobal Arboleda |
| Project Manager y arquitecto | Claude (Opus) |
| Estado | Planificación; G0 y G1 aprobados el 2026-12-10; fase 1 en marcha |
| Actualizado | 2026-12-10 |

## 1. Acta de constitución

**Propósito.** Dar a Claude, Codex y Hermes un acceso seguro a ITFlow, que será el registro oficial de proyectos, paquetes de trabajo, actividades, horas y aprobaciones.

**Objetivo de v0.1.** Gestionar un proyecto real desde un agente y verificarlo en la interfaz nativa de ITFlow.

**Criterios de éxito**
- Casos A01–A18 superados con evidencia real.
- Ninguna escritura duplicada ni acceso cruzado entre clientes o proyectos.
- Aprobaciones y cierres hechos siempre por una persona en la UI.
- Aceptación explícita del owner.

**Restricciones**
- No modificar ITFlow, sus tablas ni proyectos existentes. Sin acceso directo a la base de datos.
- No tocar Club164+, Miau-TTS, Miau-Video ni Windmill durante el desarrollo.
- Python 3.12+, SDK oficial MCP, HTTPX, Pydantic, pytest y SQLite.

**Supuestos por validar**
- La instalación del owner expone los endpoints de la sección 5.
- ITFlow admite proyectos, tickets y documentos internos con `client_id=0`.
- _Descartado el 2026-12-10:_ no hay entorno de pruebas. Solo existe la instancia de producción, con poca información (ver D-08).

## 2. Alcance

**Incluido:** las 26 herramientas de la sección 5, identidad y policy, auditoría, idempotencia, stdio y Streamable HTTP, instalador, documentación y piloto.

**Excluido de v0.1:** aprobar gates, borrar, archivar, finanzas, credenciales, usuarios, correo público, DAG de dependencias, importación de planes, reportes de portafolio y orquestación de agentes.

**Desglose del trabajo (WBS):** en [TASKS.md](TASKS.md), que es la única fuente del estado.

## 3. Organización

| Rol | Quién | Función |
|---|---|---|
| Owner | Cristobal Arboleda | Aprueba alcance, gates, UAT y producción |
| Arquitecto / PM | Claude Opus | Decide, planifica, define contratos, integra |
| Verificación y cambios puntuales | Claude Sonnet | Edita y verifica código en el repo principal |
| Lectura | Claude Haiku | Lee archivos e informa |
| Programación | Codex `gpt-6-luna`, esfuerzo medium, vía Orca Orchestration | Implementa tareas 1.x y 2.x en worktrees separados |
| Cliente de prueba | Hermes | Prueba el MCP; no aprueba |

### Matriz RACI

R = ejecuta · A = responde por el resultado · C = consultado · I = informado

| Entregable | Owner | Opus | Sonnet | Codex |
|---|---|---|---|---|
| ADR y contratos (0.x) | A | R | C | I |
| Código (1.x, 2.x) | I | A | C | R |
| Revisión y tests | I | A | R | C |
| Integración (3.1) | I | A/R | R | R |
| Sandbox (3.2) | C | A | C | R |
| UAT y producción (3.3) | A/R | C | I | I |

### Trabajo con agentes Codex

1. El arquitecto escribe un spec autocontenido: objetivo, archivos permitidos, contrato, tests y evidencia exigida.
2. Cada tarea se lanza con `worker-start --agent codex --model gpt-6-luna --effort medium` en un worktree propio, máximo 4 a la vez.
3. El agente no cambia contratos ni archivos ajenos; si lo necesita, pregunta al arquitecto.
4. Sonnet verifica diff y tests. El arquitecto decide si se integra.
5. Ningún spec contiene secretos. Los worktrees no reciben `vault/`.

**Ubicación.** El repo principal sigue en OneDrive y solo recibe cambios confirmados. Los worktrees, entornos virtuales, SQLite y repos de referencia viven en `D:\Projects\miau-itflowMCP\`.

**Respaldo.** Cada grupo de cambios validado se confirma en `main` y se sube al repo privado de GitHub. Los agentes hacen commit en su rama durante el trabajo, para no perder avances.

Los worktrees parten de un commit: los contratos de 0.2 deben estar confirmados en git antes de lanzar la fase 1.

## 4. Cronograma

No hay fechas comprometidas; se fijarán con el owner tras G1. La secuencia es:

| Ola | Tareas | Gate de salida |
|---|---|---|
| 0 | 0.1 → 0.2 | G1 |
| 1 | 1.1, 1.2, 1.3, 1.4 en paralelo | G2 |
| 2 | 2.1, 2.2, 2.3, 2.4 en paralelo | G3 |
| 3 | 3.1 → 3.2 → 3.3 | G4, G5, G6 |

**Ruta crítica por dependencias:** 0.1 → 0.2 → 1.1 o 1.2 → 2.x → 3.1 → 3.2 → 3.3.

### Gates

| Gate | Condición | Decide |
|---|---|---|
| G0 | Plan y alcance revisados (**aprobado 2026-12-10**) | Owner |
| G1 | ADR aprobado y contratos congelados (**aprobado 2026-12-10**) | Owner |
| G2 | Fundaciones integradas y tests en verde | Arquitecto |
| G3 | Herramientas completas con tests negativos | Arquitecto |
| G4 | Revisión de seguridad sin hallazgos críticos o altos | Arquitecto |
| G5 | Instalación de pruebas hecha, rollback probado y escritura piloto autorizada (D-08) | Owner |
| G6 | UAT aceptado y producción autorizada | Owner |

## 5. Costes

Sin presupuesto definido. Pendiente del owner: límite de horas y de consumo de modelos. La duración de los modelos no se registra como horas humanas facturables.

## 6. Calidad

**Definición de terminado**
- Cumple el contrato y la aceptación de su tarea.
- Tests en verde, con casos negativos, y salida adjunta.
- Sin secretos en código, logs ni fixtures.
- Diff revisado y changelog actualizado.

**Regla de evidencia:** no se marca PASS sin prueba real. Un test con mock demuestra el código, no la compatibilidad con ITFlow.

**Bloqueo de producción:** cualquier fallo en A01–A15, A17 o A18. A16 se exige para cada cliente declarado como soportado.

## 7. Riesgos

Probabilidad (P) e impacto (I): B baja, M media, A alta.

| ID | Riesgo | P | I | Respuesta | Responsable | Estado |
|---|---|---|---|---|---|---|
| R-01 | `vault/` está dentro de OneDrive y se sincroniza en texto plano | A | A | El owner decide mantenerlo: el OneDrive es personal. Claves con permisos mínimos y rotación | Owner | Aceptado |
| R-02 | La versión de ITFlow no coincide con el contrato | B | A | Resuelto: instalada 26.12.9, igual que el contrato. C-15 protege ante cambios futuros | Arquitecto | Cerrado |
| R-03 | No hay entorno de pruebas; la validación real será en producción | A | A | D-08: mocks, luego solo lectura, backup, y escritura limitada al proyecto piloto | Owner | Abierto |
| R-04 | Faltan endpoints para alguna herramienta | M | M | Registrar el bloqueo y retirar esa capacidad; no tocar core ni base de datos | Arquitecto | Abierto |
| R-05 | Los proyectos internos exigen una cuenta con acceso a todos los clientes | M | A | Allowlist en el MCP y aceptación explícita del owner | Owner | Abierto |
| R-06 | Un POST con timeout duplica datos | M | A | Estado `unknown`, conciliación y sin reintento | Codex B | Abierto |
| R-07 | Una escritura envía notificaciones a clientes | M | A | Revisar el código de ITFlow de esa versión; probar primero en el piloto interno, sin contactos | Arquitecto | Abierto |
| R-08 | Instrucciones maliciosas en tickets o documentos | M | A | Tratar el contenido como datos; policy fuera del modelo | Codex B | Abierto |
| R-09 | Conflictos entre agentes en paralelo | M | M | Worktrees, propiedad de archivos y contratos congelados | Arquitecto | Abierto |
| R-10 | OneDrive bloquea o corrompe `.git`, entornos virtuales o SQLite | M | M | Trabajo activo en `D:\Projects\miau-itflowMCP\`; copia en GitHub privado | Arquitecto | Mitigado |
| R-11 | La actualización de ITFlow falla a medias | — | — | Actualización completada por el owner, con snapshot | Owner | Cerrado |
| R-12 | La API contacta a clientes por SMS o correo, o devuelve enlaces sin login | M | A | Reglas C-05, C-09, C-11 y C-14 de [API-CONTRACT.md](API-CONTRACT.md). **Desde el 2026-12-12 el correo al cliente deja de ser solo un riesgo y pasa a ser una funcion pedida**: ver [PUBLIC-REPLIES-DESIGN.md](PUBLIC-REPLIES-DESIGN.md) y D-56. El SMS y los enlaces sin login siguen fuera de alcance | Arquitecto | **Aceptado por decision del owner** para el correo; abierto para el SMS y los enlaces |
| R-13 | El MCP actúa con los permisos del owner: ITFlow no frena un fallo del MCP y la auditoría de ITFlow no distingue a la persona del agente | M | A | Lista cerrada de endpoints sin `approve`, allowlist, auditoría propia por identidad y referencia `MCP-REF` en cada escritura | Owner | Aceptado |
| R-14 | Compartir LXC: un fallo del MCP consume recursos o expone ITFlow | B | A | Usuario propio, límites y aislamiento de systemd, escucha solo en localhost, snapshot | Arquitecto | Abierto |

## 8. Comunicaciones

| Qué | Cuándo | Dónde |
|---|---|---|
| Avance por WBS, bloqueos y decisiones | Al cerrar cada ola | Chat con el owner |
| Estado de tareas | En cada cambio | `docs/TASKS.md` |
| Errores | Al detectarlos | `docs/ERROR_LOG.md` |
| Cambios integrados | En cada integración | `CHANGELOG.md` |
| Solicitud de gate | Al cumplirse la condición | Chat con el owner |

## 9. Control de cambios

Toda ampliación de alcance necesita aprobación del owner. Una solicitud indica motivo, impacto en alcance, riesgo y tareas, y alternativa. Cambiar un contrato congelado requiere decisión del arquitecto y aviso a los agentes afectados.

| ID | Fecha | Cambio | Impacto | Estado |
|---|---|---|---|---|
| — | — | Sin solicitudes | — | — |

## 10. Decisiones

| ID | Fecha | Decisión | Motivo | Estado |
|---|---|---|---|---|
| D-01 | 2026-12-10 | Opus decide, Sonnet cambia y verifica, Haiku lee, Codex Luna medium programa vía Orca | Instrucción del owner | Aprobada |
| D-02 | 2026-12-10 | "Luna" es `gpt-6-luna`, la versión más reciente disponible en Codex local | También existe `gpt-5.6-luna` | Aprobada |
| D-03 | 2026-12-10 | El changelog vive en `CHANGELOG.md`, no en la raíz como dice la sección 10 | Instrucción del owner; evita duplicarlo | Aprobada |
| D-04 | 2026-12-10 | La tarea 2.1 también depende de 1.2 | Incluye mutaciones que necesitan policy e idempotencia | Aprobada |
| D-05 | 2026-12-10 | A01 también bloquea producción | La sección 9 lo omite, pero sin conexión nada más es verificable | Aprobada |
| D-06 | 2026-12-10 | `request_approval` solo crea la solicitud; ninguna herramienta aprueba | Aclara la sección 5 | Aprobada |
| D-07 | 2026-12-10 | "Estadísticas" en 2.1 equivale a `get_project_status` | No hay otra herramienta de estadísticas en el contrato | Aprobada |
| D-08 | 2026-12-10 | Sin sandbox, la prueba real va por etapas: mocks → lectura en producción → backup de ITFlow → escritura solo en el proyecto piloto, con autorización del owner | Solo existe producción; sustituye el "sandbox" de la definición | Por confirmar |
| D-09 | 2026-12-10 | Repo en OneDrive, trabajo activo en `D:\Projects\miau-itflowMCP\` y remoto privado en GitHub | El owner quiere protegerse de pérdidas de trabajo | Aprobada |
| D-10 | 2026-12-10 | Commit a `main` y push por cada grupo de cambios validado | Instrucción del owner | Aprobada |
| D-11 | 2026-12-10 | Los contratos se fijan contra ITFlow 26.12.9 (`3086ada`); mínimo soportado: 26.12 | Es la primera serie con los endpoints necesarios | Aprobada |
| D-12 | 2026-12-10 | Adaptador propio, sin fork ([ADR-001](ADR-001.md)) | El proyecto existente reintenta POST y no tiene identidad ni roles | Aprobada |
| D-13 | 2026-12-10 | El MCP usa el usuario de ITFlow del owner | Decisión del owner. Se había propuesto una cuenta separada; el riesgo residual es R-13 | Aprobada |
| D-14 | 2026-12-10 | En v0.1 solo se crean documentos internos (`client_id=0`) | Los de clientes quedarían visibles en su portal | Aprobada |
| D-15 | 2026-12-10 | El MCP se instala en el mismo LXC que ITFlow | Instrucción del owner; se aísla con usuario de sistema propio y sin acceso a los archivos de ITFlow | Aprobada |
| D-16 | 2026-12-10 | El MCP se usará en la dirección local (LAN) del LXC; fuera de loopback exige TLS y hosts explícitos. No se publica en internet | El uso en la LAN lo decide el owner; el diseño de TLS (uvicorn, `MCP_TLS_*`, `MCP_ALLOWED_HOSTS` explícito) es del arquitecto | Aprobada |
| D-17 | 2026-12-10 | El filtro de direcciones de origen lo hace el propio MCP (`MCP_ALLOWED_SOURCES`), no un firewall del host | Un firewall (nftables) en el LXC de producción puede fallar en un contenedor sin privilegios, otras reglas pueden vaciarlo y toca la red de la máquina que sirve ITFlow. Decisión del arquitecto | Aprobada |
| D-18 | 2026-12-11 | El instalador deshace los fallos normales, pero no se recupera solo de un corte de luz: antes de cada operación se toma un snapshot del LXC | La recuperación automática añadía mucho código con permisos de administrador para un caso que el snapshot ya cubre | Decidida por el arquitecto; informada al owner |
| D-19 | 2026-12-11 | El instalador se rediseña: una sola función activa una versión, y deshacer es activar la anterior. Se prueba con systemd real en un Debian 13 desechable (distro WSL `miau-itflow-test`), no con un sistema simulado | El diseño anterior, del arquitecto, era demasiado complejo: tras una actualización fallida o una vuelta atrás podía quedar en marcha la versión equivocada, y la simulación lo ocultaba | Decidida por el arquitecto; informada al owner |
| D-20 | 2026-12-11 | El MCP llama a ITFlow por `http://127.0.0.1` con la cabecera `Host: flow.miautrix.tech`. Se permite HTTP sin TLS solo cuando la dirección es de loopback y está escrita así en la configuración; cualquier otra dirección sigue exigiendo HTTPS validado | Apache sirve el certificado autofirmado de Debian y el nombre público resuelve a Cloudflare: por el nombre, la llave de API saldría a internet y volvería aunque el MCP esté en la misma máquina. Por loopback no sale del kernel del LXC | Aprobada por el owner el 2026-12-11 |
| D-21 | 2026-12-11 | El MCP se publica en `mcp-flow.miautrix.tech`, registro A a 10.11.1.30 en modo DNS only, con certificado de Let's Encrypt emitido por validación DNS-01 mediante certbot y un token de Cloudflare acotado a `Zone:DNS:Edit` de esa zona | Ninguna autoridad pública emite para una IP privada, y un autofirmado obliga a configurar cada equipo que se conecte. El costo es que la IP interna queda visible en el DNS público, que no es alcanzable desde fuera | Aprobada por el owner el 2026-12-11 |
| D-22 | 2026-12-11 | El repositorio se licencia bajo AGPL-3.0-or-later, con el copyright a nombre del owner, aviso en el README y atribuciones de terceros verificadas desde los metadatos instalados | El owner quiere reconocimiento de autoría y que el proyecto siga siendo abierto. MIT da lo primero pero no lo segundo: permite cerrar y revender el código. La AGPL además cubre el caso de ofrecerlo como servicio por red, que es el uso natural de un MCP. Ninguna dependencia es copyleft fuerte, así que no hay conflicto | Aprobada por el owner el 2026-12-11 |
| D-23 | 2026-12-11 | Sustituye el mecanismo de certificado de D-21. El MCP se publica en `mcp-flow.miautrix.tech` con un **certificado de origen de Cloudflare de 730 días**, creado por el owner en el panel y colocado por él en el contenedor. Se eliminan certbot, el token de Cloudflare, el gancho de renovación y el subcomando `renew`. Cada cliente confía en la raíz de origen de Cloudflare **por proceso** (variable de entorno), nunca en el almacén del sistema | La revisión de `6dbac9b` midió dos fallos reales del camino con certbot: la primera emisión queda esperando una respuesta interactiva que nadie puede dar, y una renovación interrumpió una escritura ya aplicada dejándola en `unknown` tras 20,979 s. Sin renovación automática desaparece ese riesgo recurrente y mucho código privilegiado. El costo es que el certificado no es de confianza pública y hay que configurar los tres clientes una vez, y que la caducidad en dos años pasa a ser responsabilidad del owner: `status` y `check` la informan | Aprobada por el owner el 2026-12-11 |
| D-24 | 2026-12-11 | Hermes no se declara cliente soportado en v0.1. El caso de aceptación A16 se valida solo con Claude Code y Codex. Los pasos de Hermes quedan documentados en el runbook, marcados como no aplicables | Su cliente valida TLS contra el almacén de certificados de Windows y no admite una raíz por proceso. Con el certificado de origen de D-23, conectarlo exigiría importar la raíz de Cloudflare al almacén del sistema, y entonces cualquier programa de ese equipo aceptaría cualquier certificado emitido por Cloudflare, para cualquier nombre. La sección 9 de la definición admite esto: A16 exige validar los clientes que se declaren soportados | Aprobada por el owner el 2026-12-11 |
| D-25 | 2026-12-11 | El árbol TLS del servicio se administra en `/etc/miautrix-itflow-mcp/tls`, cuyo padre pertenece a root, y no en `/var/lib/miautrix-itflow-mcp`. La clave privada queda `USER:USER 0600`: la frontera de privilegio la da el directorio padre de root, no el dueño del archivo. La redacción inicial de esta decisión decía `root:USER 0640`, que choca con la validación congelada «0600 o más estricto»; se corrigió en la ronda 7 antes de programarla, y en el servidor real se midió `0600 miautrix-itflow-mcp:miautrix-itflow-mcp` | La revisión de la ronda 6 midió que el estado del servicio es `USER:USER 0700`. El subárbol TLS era de root, pero su entrada de directorio vivía en un padre donde la cuenta del servicio tiene escritura, así que esa cuenta podía sustituirlo y dirigir las escrituras del instalador privilegiado. El diseño promete que el proceso expuesto a la red corre sin privilegios; un camino que le permite gobernar a root anula esa promesa (ERR-033) | Decisión del arquitecto; encargada en la ronda 7 |
| D-26 | 2026-12-12 | El alcance de la definición v0.1 se publica como versión **1.0.0** en lugar de 0.1.0. Lo que la definición ponía en v0.2 (dependencias DAG, operaciones reanudables, importación de planes con preview/diff) y v0.3 (reportes de portafolio, Windmill y Hermes) pasa a 1.1 y 1.2, y se documenta que no está construido | El alcance de v0.1 quedó completo, con 1075 pruebas en verde, 43 defectos cerrados y la instalación hecha y medida en el servidor real. El roadmap original reservaba 1.0 para después de v0.2 y v0.3, así que el número se adelanta respecto de ese plan: el riesgo es que alguien lea «1.0» y espere las funciones de v0.2 y v0.3. Se mitiga diciéndolo explícitamente en el README, en PROJECT.md y en las notas de versión | Decisión del owner el 2026-12-12, con la objeción del arquitecto planteada y resuelta por él |
| D-27 | 2026-12-12 | El MCP se publica en internet a través de un **túnel de Cloudflare** ya existente en otro LXC, que alcanza `https://10.11.1.30:8765` por la LAN con `originServerName = mcp-flow.miautrix.tech`. Los clientes usan `https://mcp-flow.miautrix.tech/mcp`, sin puerto, y validan con el certificado público de Cloudflare: **ninguna configuración de confianza en el cliente**. Se revierte la regla de D-20 y del README de no exponer el MCP a internet ni a través de Cloudflare, y se abandona la confianza por proceso de D-23. El acceso se restringe con una regla de WAF a la IP pública del owner | La confianza por proceso de D-23 es **inalcanzable para Codex en Windows**: usa `rustls-platform-verifier`, que delega la cadena al motor de Windows, así que `CODEX_CA_CERTIFICATE` no se aplica a la conexión MCP y el certificado de origen falla con `PartialChain`. Medido: sin la raíz, `PartialChain`; aportándola, `UntrustedRoot`; solo instalándola en el almacén de Windows funcionaría, que es justo lo que D-24 rechazó para Hermes. El túnel resuelve la confianza para todo cliente presente y futuro y elimina el certificado que había que rotar. El costo, en S-16 de SECURITY.md: Cloudflare ve el tráfico en claro, el filtro de origen del servidor deja de distinguir clientes, y la protección de bots puede rechazar clientes por su user agent | Decisión del owner el 2026-12-12, con las tres consecuencias planteadas antes de ejecutarla |
| D-28 | 2026-12-12 | Habrá un **panel de administración web en la versión 1.5**, con los tres ejes que eligió el owner: administración completa (incluido conmutar el modo de escritura y las allowlists globales), servido en la **raíz del mismo hostname** (`https://mcp-flow.miautrix.tech/`, con el MCP intacto en `/mcp`), y autenticación por **formulario con sesión** (contraseña hasheada, cookie firmada, expiración, cierre de sesión y bloqueo por intentos) | Administrar el MCP hoy es editar un TOML por SSH y reiniciar. Sirve para dos identidades de lectura y no para identidades por proyecto, tokens que rotan y operaciones `unknown` que hay que conciliar. La definición completa, con el riesgo de la combinación elegida escrito sin adornos, está en `docs/GUI-1.5.md` | Decisión del owner el 2026-12-12, tomada sobre tres alternativas por eje |
| D-29 | 2026-12-12 | El panel **no edita datos de ITFlow** —ni tickets, ni proyectos, ni documentos— y **no aprueba gates humanos** | Para escribir en ITFlow están las herramientas MCP, con idempotencia, relectura de verificación y auditoría. Un panel que escribiera por su cuenta duplicaría ese camino sin sus garantías. Lo de los gates humanos es la regla más antigua del proyecto | Arquitecto, dentro de la definición aprobada |
| D-30 | 2026-12-12 | **SUSTITUIDA POR D-35 el mismo dia.** Decia: las identidades **siguen viviendo en `identities.toml`** y no se mueven a SQLite, aunque un panel las administre | El instalador respalda la base SQLite **automáticamente antes de cada `upgrade`**. Si las identidades vivieran ahí, un `rollback` rutinario haría **revivir tokens revocados** en silencio: un token revocado por sospecha de fuga volvería a valer. Mientras vivan en un archivo que el respaldo automático no incluye, revocar es definitivo. Se paga con escritura atómica de archivo en vez de transacciones | Arquitecto. Cualquier propuesta futura de moverlas a la base de datos debe responder primero a esta razón |
| D-31 | 2026-12-12 | `server.env` fija **techos** y el panel solo puede restringir: el valor efectivo de cada ajuste es la **intersección** de lo que autorizó el instalador y lo que eligió el panel, nunca la unión | Acota el daño de un panel comprometido a lo que el instalador ya permitía. En particular, `MCP_READ_ONLY=true` en `server.env` es una cerradura dura que el panel no puede abrir, así que **una instalación nueva es inmune** en ese punto, y el panel no puede dar acceso a un cliente de ITFlow que el instalador no haya listado | Arquitecto, como contrapeso explícito al alcance «administración completa» |
| D-32 | 2026-12-12 | El panel **recarga la configuración en caliente** y **no reinicia la unidad de systemd**. No se le concede ningún privilegio, ni una entrada de `sudoers` acotada | Reiniciar la unidad exige privilegios que el usuario del servicio no tiene; concederlos convertiría un panel comprometido en ejecución de comandos como root. La recarga cubre el 100% de lo que el panel puede cambiar; lo que de verdad necesita reinicio (TLS, puerto, dirección, rutas de ITFlow) vive en `server.env`, que el panel no toca | Arquitecto. El owner pidió administración completa «desde el navegador»; esta es la única parte que el diseño **no** le concede, con su razón, y el botón de reinicio queda como decisión nueva que recomiendo en contra |
| D-33 | 2026-12-12 | **ENMENDADA POR D-39 el mismo dia.** Decia: el panel no añade **ninguna dependencia en tiempo de ejecución**: HTML, CSS y JavaScript estáticos servidos desde el paquete, API JSON, y `hashlib.scrypt` de la biblioteca estándar en lugar de argon2id | La revisión de seguridad y dependencias de 3.1b se cerró sin vulnerabilidades conocidas y mantener eso barato vale más que la comodidad de un motor de plantillas. argon2id sería mejor que scrypt, pero `argon2-cffi` es una dependencia nueva; scrypt en la estándar es defendible | Arquitecto |
| D-34 | 2026-12-12 | El panel es **opt-in**: `MCP_GUI_ENABLED` vale `false` por defecto y un `upgrade` no lo activa | Un upgrade de 1.0.x a 1.5 no debe cambiar nada observable para Claude Code ni Codex mientras el owner no encienda el panel a propósito | Arquitecto |
| D-35 | 2026-12-12 | Identidades, tokens, usuarios del panel y configuración **migran de TOML a SQLite**, siempre y solo hacia delante. Sustituye a D-30 | El owner quiere administrar todo desde el panel, y una transacción es el medio natural para eso. El conflicto que motivaba D-30 —el respaldo automático de la base reviviría tokens revocados tras un `rollback`— lo resolvió por el otro lado, con D-36 | Decisión del owner el 2026-12-12, tomada con el riesgo explicado delante: «no es una herramienta pública aún o de gran uso» |
| D-36 | 2026-12-12 | **1.5 no tiene rollback.** El instalador rechaza explícitamente volver de 1.5 a una versión anterior, en vez de permitirlo y dejar una base que 1.0.x no entiende. La red de seguridad pasa a ser la snapshot de Proxmox antes del upgrade, más emitir tokens nuevos si algo falla | Es lo que hace cierta a D-35: sin rollback no hay respaldo que restaurar, así que revocar sigue siendo definitivo. El respaldo previo se sigue tomando, para análisis y reconstrucción a mano | Decisión del owner. **A revisar en cuanto haya terceros con tokens**: para un solo owner una resurrección silenciosa es un inconveniente, con terceros es un incidente |
| D-37 | 2026-12-12 | El panel administra **usuarios del panel** además de identidades MCP: listarlos, cambiar su correo de contacto, restablecer su contraseña y rotar keys. **Sin roles de administración** —todos pueden lo mismo, y `admin_audit` dice quién hizo qué— y **sin correo saliente** | El owner pidió multiusuario «pero solo el admin y el admin_audit». El correo es una etiqueta de contacto, no un canal: SMTP traería una dependencia, credenciales de correo en el mismo host y una vía de salida desde un panel que ya puede habilitar escritura | Decisión del owner, con el detalle de no mandar correo como decisión del arquitecto y anotada como pregunta abierta |
| D-38 | 2026-12-12 | `admin_audit` vive **en la misma base** que la auditoría del MCP | Decisión del owner. Es lo más simple y lo deja junto al rastro que acompaña | Consecuencia aceptada: un análisis hecho sobre un respaldo anterior verá también un rastro administrativo anterior |
| D-39 | 2026-12-12 | Los secretos **recuperables** se cifran en reposo con **AES-GCM** y clave `MCP_SECRET_KEY` del entorno, generada por el instalador, con derivación HKDF por tipo y un subcomando de rotación. Las **huellas de token y los hashes de contraseña no se cifran**. Enmienda a D-33: declara `cryptography` como dependencia **directa** | El owner pidió cifrar «las keys guardadas en la base y passwords». Cifrar una huella `sha256` no aporta nada: el servidor la compara en cada petición, descifraría siempre, y la clave está en el mismo host; quien se lleve la base se lleva el `.env`. El cifrado se gana su sitio donde el secreto debe volver en claro, y hoy eso es exactamente uno: la API key de ITFlow. La biblioteca estándar no trae cifrado autenticado, y `cryptography` ya está en el árbol de forma transitiva, pero depender por accidente de lo que arrastra otro paquete no es depender | Arquitecto, sobre la intención del owner. El costo se declara en vez de disimularlo |
| D-40 | 2026-12-12 | La configuración de ITFlow —**API key, dirección web y Host**— es editable entera desde el panel, con una condición: **cambiar la dirección obliga a reintroducir la API key** | El owner eligió «todo desde el panel» con el riesgo delante: si un intruso reapunta el MCP a un servidor suyo, la API key de ITFlow viaja allí en la primera llamada. La condición no le quita nada —un campo más en una pantalla que se usa casi nunca— y hace que quien solo tenga el panel no pueda usar el reapuntado para extraer la key guardada | Decisión del owner; la condición, del arquitecto, y entra en 1.5 |
| D-41 | 2026-12-12 | El panel **no muestra ningún contenido de ITFlow**: ni tickets, ni proyectos, ni documentos, ni el texto de las operaciones registradas | Decisión del owner: «no, solo vamos a administrar usuarios, tokens, acceso a la plataforma desde qué redes y configuración de ITFlow». Elimina de golpe una clase entera de riesgo, porque no hay texto de clientes que renderizar en un panel expuesto a internet | Decisión del owner, y la más barata de todas las que tomó |
| D-42 | 2026-12-12 | El desarrollo del propio MCP se lleva en **ITFlow, proyecto 1 (`PRJ-1`, `miau-itflowMCP`)**, creado por el MCP mismo. ITFlow lleva el **estado y las horas**; `docs/` en git sigue siendo la fuente de verdad del contenido | Es la primera escritura productiva del servidor y la prueba más honesta que existe: la herramienta se administra con la herramienta. Los documentos del MCP son internos (`client_id = 0`) y no se enlazan a un proyecto, así que repartir el contenido entre ITFlow y git no es una preferencia sino lo que la API permite | Decisión del owner. El proyecto quedó verificado (`verification: verified`) |
| D-43 | 2026-12-12 | La sesión del arquitecto recibe su **propia identidad `claude-pm`** (orchestrator, `client_ids = [1]`, `project_ids = []`), en vez de reusar el token de `claude-orchestrator` que usa Codex | El owner eligió darle token propio con la alternativa delante. Reusar el token hace que la auditoría no pueda distinguir si una escritura la hizo Codex o el arquitecto, que es precisamente la pregunta que la auditoría existe para responder. `project_ids = []` la deja alcanzando solo los proyectos que el propio MCP creó | Decisión del owner. La contrapartida la asumió explícitamente: la sesión del arquitecto puede escribir en ITFlow |
| D-44 | 2026-12-12 | **Una API key de ITFlow por identidad MCP**, cifrada en reposo, entra en el alcance de 1.5. Hoy hay una sola key por proceso y no se toca en 1.0.x. Se rechaza la alternativa de **un proceso MCP por agente** | El owner quiere que lo que ITFlow muestra como autor sea el agente que de verdad escribio, y ITFlow lo soporta nativamente con cuentas de servicio y keys emitidas «acting as». Hoy la key vive en las cabeceras por defecto del cliente httpx y el puerto `ITFlowApi` no recibe la identidad, asi que no hay donde elegirla. Un proceso por agente se rechaza por una razon medible: `storage/database.py` toma un `fcntl.flock` exclusivo durante toda la vida del proceso, asi que tres procesos no pueden compartir `operations.sqlite3`, y tres ficheros de auditoria costarian el rastro unico para comprar atribucion | Ampliacion de alcance aprobada por el owner. Pasada al worker de 1.5 el mismo dia, mientras escribia el esquema, para que la ronda 1 reserve sitio y no haga falta una segunda migracion. **No se implementa en la ronda 1**: solo almacenamiento, con `null` significando «usar la key del proceso» |
| D-45 | 2026-12-12 | **Precision de D-40, no enmienda.** El panel llega a ser dueno de la key por defecto de ITFlow, pero en una ronda posterior y con tres reglas: la key guardada manda en cuanto existe; el fichero de `server.env` queda solo como **semilla de arranque y via de recuperacion**; una key guardada se **reemplaza pero no se borra**, y la fuente en uso es observable en `itflow_health` —la fuente, nunca el valor— | El worker detecto que el alcance de D-44 dejaba la key del proceso en manos del proceso, lo que contradice «todo desde el panel». No hay que revisar la intencion del owner: lo que cambia es el orden. La regla de no borrar cierra, por dos lineas de diseno, la misma forma de resurreccion del hallazgo 2 del revisor: si una fila se pudiera borrar, el servidor volveria en silencio a la key que el fichero todavia guarda | Arquitecto, sobre la intencion ya aprobada del owner. **No se implementa en la ronda 1** |
| D-46 | 2026-12-12 | La fecha de expiracion de una key guardada es **metadato del operador, no verdad**: `itflow_health` puede avisar con ella, nunca presentarla como verificada, y su ausencia **no** significa «no expira» | ITFlow guarda el valor real en `api_keys.api_key_expire` y no lo expone por la API que usamos. La senal autoritativa de una key vencida sigue siendo que toda lectura se deniega, que es justo lo que ERR-050 volvio reportable. Un aviso que presuma de saber la fecha es peor que no avisar | Arquitecto. Lo pidio el disenio del worker, que proponia guardar `expires_at` sin decir de que clase de dato se trata |
| D-47 | 2026-12-12 | Las **diez entradas de tiempo** del paquete MST-5 registran **tiempo transcurrido de reloj** del desarrollo de 1.0, medido del historial de git, y **no** tiempo humano. Cada entrada lo dice en su propio texto | Instruccion expresa del owner, tomada despues de que el arquitecto planteara la objecion dos veces: el contrato de `log_work` dice «Record real human time only, never model runtime». La objecion era real y el owner decidio; lo que queda es que el registro no se pueda malinterpretar, y para eso la advertencia va dentro de cada entrada, no solo en el ticket. El riesgo que el contrato protege es facturar tiempo de modelo a un cliente, y aqui el cliente es la propia empresa del owner y el ticket es no facturable | Decision del owner. **Si alguna vez hay un cliente de verdad, esta excepcion no se extiende a el** |
| D-48 | 2026-12-12 | El cierre de MST-5 **lo hace el owner en la UI de ITFlow**, no el agente | `resolve_work_package` lo rechazo con `precondition_failed` y `blockers: [{type: contact, id: 1}]`: ITFlow engancho el contacto primario del cliente al crear el ticket, y el MCP no resuelve un ticket con contacto porque resolverlo puede notificar al cliente. Es el diseno funcionando, y es un gate humano, que el agente no aprueba por cuenta propia | Comportamiento del servidor, no decision nueva. Queda escrito porque es la primera vez que un gate humano se activa de verdad |
| D-49 | 2026-12-12 | El agente del proyecto 2 recibe su **propia identidad `claude-mail`** (orchestrator, `client_ids = [1]`, **`project_ids = [2]`**), en vez de reusar el token de `claude-pm` | El owner pidio reusar la misma clave «xq ambos son Claude», y su objetivo real ya se cumple en la capa de ITFlow: las dos sesiones escriben con la misma API key, asi que ITFlow firma las dos como `Claude-Agent`. Reusar el token MCP no haria falta para eso y costaria dos cosas: la auditoria dejaria de distinguir que agente escribio, que es lo que el propio owner rechazo horas antes, y obligaria a ampliar `claude-pm` al proyecto 2, dando al agente del servidor de correo permiso de escritura sobre el proyecto del MCP. `project_ids = [2]` es lo contrario: alcanza solo su proyecto. Medido antes de decidir: `projects_created` solo contiene el proyecto 1, asi que `claude-pm` con `project_ids = []` **no** alcanza el proyecto 2 de todos modos | Arquitecto, sobre el objetivo del owner. Las dos capas se separan a proposito: atribucion compartida en ITFlow, identidad distinta en la auditoria del MCP. **Enmienda del 2026-12-13**: la frase «`project_ids = [2]` es lo contrario: alcanza solo su proyecto» **era falsa cuando se escribio**. La excepcion de «proyecto creado por este MCP» no exigia que la identidad no nombrara proyectos, asi que `claude-mail` alcanzaba tambien el proyecto 1, que es justo el permiso que esta decision decia estar evitando. Medido en produccion y corregido en 1.1.3 (ERR-058). La decision sigue en pie; lo que estaba roto era su implementacion |
| D-50 | 2026-12-12 | Las fases de proyecto son de **solo lectura** en el MCP: se exponen en `get_project` y se pueden asignar a un ticket con `phase_id`, pero el MCP no crea, renombra, reordena ni cierra una fase | ITFlow no tiene endpoint de fases. Lo que si tiene es que `projects/read.php?project_id` **ya devolvia** `phases` y nuestra entidad `Project` las descartaba, con un docstring que decia «Phases are not exposed». Corrijo lo que dije al owner: no eran ilegibles, eran invisibles por decision nuestra. Escribir una fase exigiria tocar la base de datos o la UI, y ninguna de las dos es una via que el MCP use | Arquitecto, con el alcance aprobado por el owner («si metela en 1.1») |
| D-51 | 2026-12-12 | El MCP **no valida** que la fase pertenezca al proyecto antes de escribir: manda `ticket_project_phase_id` y deja que ITFlow lo rechace | `tickets/ticket_model.php:117-134` ya lo valida y devuelve 400 sin escribir nada, asi que el rechazo es definitivo y seguro. Replicarlo aqui significaria leer la lista de fases y decidir con ella, y esa lista puede cambiar entre la lectura y la escritura: la validacion local seria mas debil que la del servidor y ademas podria contradecirla. El coste es que el llamante recibe `upstream_rejected` sin el texto de ITFlow, porque el cliente no reenvia mensajes de rechazo de escritura, y eso no se cambia en 1.1 | Arquitecto. Es la misma linea que D-13: no duplicar una regla cuyo dueno es ITFlow |
| D-52 | 2026-12-12 | La contrasena de descifrado de credenciales de ITFlow vive **en el LXC**, no en el Windows del agente. El broker local pide al MCP y el MCP entrega; la maquina que controla el PC no guarda ningun secreto de ITFlow | Decision del owner sobre la recomendacion del arquitecto. La maquina Windows es la pieza expuesta: es la que se controla a distancia y la que abre Chrome, y una pagina hostil es un camino real de inyeccion, que es la misma razon por la que ya tratamos el texto de ITFlow como dato no confiable. Ademas deja una sola auditoria, la del MCP, que hoy no guarda ningun secreto | Decision del owner. El costo se declara: seria la primera vez que el MCP devuelve un secreto en claro por la red, y por eso el destinatario no puede ser el modelo |
| D-53 | 2026-12-12 | El MCP **nunca** entrega la semilla OTP de una credencial. Cuando haga falta un segundo factor, calcula el TOTP y entrega **el codigo de seis digitos** | Decision del owner sobre la recomendacion del arquitecto. Entregar la semilla es entregar el segundo factor para siempre; entregar el codigo es entregar algo que caduca en treinta segundos. La diferencia en dano si algo se filtra es enorme y el coste de implementarlo es pequeno | Decision del owner |
| D-54 | 2026-12-12 | `create_credential` **genera el secreto en el servidor** por defecto y devuelve solo metadatos. Pasar un valor explicito es un modo aparte, y su descripcion dice que ese valor paso por el modelo | Arquitecto, corrigiendo su propia propuesta antes de implementarla. La version ingenua se contradecia: si el agente pasa la contrasena como argumento, esa contrasena ya estuvo en su contexto, asi que «crear sin ver» no escondia nada mas que «leer». El modo explicito se queda porque a veces el agente acaba de fijar esa contrasena en un sistema y tiene que guardarla. La auditoria guarda solo un hash del payload (`runner.py:1228-1231`), asi que el valor no se almacena; se anota igual que el hash de una contrasena corta es adivinable sin prisa | Arquitecto. Es una mejora del objetivo del owner, no un cambio de alcance |
| D-55 | 2026-12-12 | La entrega del secreto **no es una herramienta MCP**: es una ruta HTTP autenticada aparte, en el mismo servidor, que solo alcanza la identidad del broker | Arquitecto, y es una consecuencia, no una preferencia: el resultado de una herramienta es visible al modelo por definicion, asi que cualquier diseno que entregue el secreto por ahi no esconde nada. Lo contrario seria decir que esta protegido cuando no lo esta | Arquitecto. Queda escrito porque es la clase de cosa que se olvida al implementar y se descubre tarde |
| D-56 | 2026-12-12 | El MCP podra enviar **respuestas publicas** a clientes, que en ITFlow envian correo al contacto y a las personas en copia, y lo hara **de forma autonoma**, sin liberacion humana. Version 1.4, despues de 1.2 y 1.3 de credenciales | Peticion del owner: «debemos en el GUI anadir que las notas sean publicas o internas». El arquitecto midio lo que implica y **recomendo que una persona liberara cada respuesta**; el owner eligio autonomo para que el agente pueda reemplazarlo cuando esta lejos, que es el objetivo. Lo que queda escrito, una vez y sin repetirlo: es la primera escritura irreversible del MCP y la primera hacia un tercero, y es la decision que permite que una inyeccion de instrucciones en un ticket acabe en un correo a un cliente. Retira S-07 y materializa R-12 a proposito | **Decision del owner**, tomada despues de que el arquitecto planteara la objecion. Los cerrojos que no necesitan a una persona se conservan: interruptor global apagado por defecto, capacidad por identidad, limite de frecuencia y auditoria de cada envio |
| D-57 | 2026-12-12 | `get_ticket` gana una bandera explicita para devolver tambien las respuestas publicas, apagada por defecto, con el texto del cliente marcado como dato no confiable | Decision del owner sobre la recomendacion del arquitecto. Sin leer lo que escribio el cliente, el agente redactaria a ciegas y la funcion no serviria. El costo es que el texto del cliente entra en el contexto del modelo, que es la superficie de inyeccion de S-08; la bandera explicita y apagada por defecto hace que entre solo cuando alguien lo pide | Decision del owner |
| D-58 | 2026-12-12 | La capacidad de responder publicamente es una **herramienta aparte**, `add_public_reply`, y **no** una bandera booleana en `add_internal_note` | Arquitecto. Un booleano en una herramienta que un agente llama cien veces al dia es el mecanismo por el que se manda un correo a un cliente por accidente. Separadas, el agente tiene que elegir la herramienta de enviar correo, y el rol minimo, la auditoria y los limites pueden ser distintos | Arquitecto, detalle de implementacion de D-56 |
| D-59 | 2026-12-13 | La excepcion de alcance «proyecto creado por este MCP» se aplica **solo** a una identidad que escribe `project_ids = []`. Una lista explicita de proyectos es una lista blanca y significa exactamente eso. `None` y `[]` dejan de ser equivalentes | ERR-058: la regla anterior hacia inutil cualquier lista explicita en cuanto el MCP creaba un proyecto, porque `projects_created` es global y no por identidad. Se midio en produccion: `claude-mail` leyo todo el proyecto 1 y paso la autorizacion de escritura sobre un ticket suyo. Se escogio la condicion mas estrecha que **no** rompe lo que ejecutamos: `claude-pm` y `claude-orchestrator` tienen `project_ids = []` y siguen igual | Arquitecto. Es una **reduccion** de alcance, no una ampliacion, y restaura la intencion de D-49. El costo se declara: una identidad con lista explicita pierde «crear un proyecto y trabajar en el», y el arreglo completo —registrar quien creo cada proyecto— queda anotado como deuda, no como hecho |
| D-60 | 2026-12-13 | **El panel nunca crea usuarios administradores**, ni ahora ni mas adelante. El unico camino de provision es un subcomando `admin-create` del instalador, que es lo que la seccion 10 de `GUI-1.5.md` siempre dijo y nadie habia escrito. Una prueba fija que no existe verbo HTTP que cree un usuario del panel | Decision del owner, que ya estaba tomada en D-37 y el arquitecto volvio a abrir por error. Sus palabras: «no solo sirve para resetear contrasenas no crear mas eso ya habia quedado definido antes». El efecto de seguridad es real: crear un administrador es la accion con la que un panel comprometido se multiplica, y dejarla fuera no cuesta nada porque ya hay que entrar por SSH para el TLS y para `MCP_SECRET_KEY`. El borrado de G27 deja de ser una puerta de un solo sentido porque el subcomando existe | Decision del owner. El arquitecto deja escrito su propio error: planteo como hueco abierto algo que D-37 ya resolvia |
| D-61 | 2026-12-13 | El panel **muestra datos de auditoria por usuario**: ultimo inicio de sesion correcto y ultimo intento fallido con su fecha y direccion, intentos acumulados y estado de bloqueo, cuando se restablecio la contrasena y que administrador lo hizo, cuando se creo el usuario y por quien, y cuantas sesiones tiene activas | Ampliacion pedida por el owner el mismo dia: «y ver datos de auditoria como ultimo login y esas cosas pero no crear». Entra en la ronda 3, dentro del visor de auditoria. Arrastra una migracion nueva, porque `admin_users` no tiene columna de ultimo acceso y la seccion 5 no la listaba. El contador de intentos y las sesiones siguen **en memoria** por D-32: lo que se persiste es el ultimo intento fallido, no el contador, y la pantalla debe decir que se reinicia con el proceso en vez de fingir persistencia que el diseno rechazo | Ampliacion de alcance aprobada por el owner |
| D-62 | 2026-12-13 | **Solo el owner resuelve, cierra o marca completos los tickets y tareas de ITFlow.** Los agentes escriben el estado como nota interna y dicen que algo esta listo para cerrar, pero no cambian el estado. Alcanza al arquitecto igual que a los demas: `resolve_work_package` y `complete_task` dejan de usarse | Decision del owner tras ver fallar cinco `resolve_work_package` del agente de correo con `precondition_failed`. Sus palabras: «queda como proceso que yo cierro los tickets o los marco como completos». Cerrar es el juicio de que el trabajo esta hecho y aceptado, y ese juicio es suyo. Las precondiciones de cierre existen para frenar a un agente que declara algo terminado; que cierre solo el owner elimina la pregunta en vez de depender de la comprobacion | Decision del owner. Las herramientas **no se retiran**: siguen existiendo y seguiran probadas, porque la regla es de proceso y el owner puede cambiarla |
| D-63 | 2026-12-13 | **Toda correccion futura se implementa sobre 1.5.** Las lineas 1.0.x, 1.1.x y 1.2 quedan cerradas: no reciben mas parches. Un defecto que aparezca en produccion se arregla en 1.5 | Decision del owner: «cualquier correcion futura se implementa sobre 1.5 ya lo anterior se da por cerrado». Evita mantener dos lineas a la vez, que es lo que obligo a fusionar `main` en la rama del panel dos veces en un dia. **Tres consecuencias que el owner debe tener delante:** (1) el servidor tendra que ir a 1.5 antes de poder instalar cualquier arreglo, (2) 1.5 **no tiene rollback** por D-36 y migra los datos siempre por D-35, asi que a partir de ese upgrade la red de seguridad es la snapshot de Proxmox y emitir tokens nuevos, no volver atras, y (3) las herramientas de credenciales de 1.2, hoy fusionadas y sin instalar, llegaran a produccion dentro de 1.5 y no antes | Decision del owner. Las consecuencias las anota el arquitecto, no las decide |
| D-64 | 2026-12-13 | **Se adopta el roadmap de producto hasta 2.0** como direccion aprobada, guardado en `docs/ROADMAP-2.0.md` sin cambios. Cada version se ejecuta de una en una, y la primera tarea de cada una es el inventario de lo existente contra el roadmap | Orden del owner: «vamos a seguir este road map 1 version a la vez». Sustituye al roadmap anterior donde sean incompatibles, y conserva las decisiones y la funcionalidad que ya trabajan |
| D-65 | 2026-12-13 | **Dos entregables de 1.6.x se mueven a 2.0**: el ensayo de recuperacion desde snapshot con reconciliacion (RG08) y la segunda barrera de acceso delante del panel expuesto. Cloudflare Access queda anotada como la opcion probable para 2.0, no decidida | Decision del owner: «por ahora cloudflare es nuestra opcion para 2.0 ya veremos, la prueba movemos a 2.0». Consecuencia aceptada y escrita: hasta 2.0 el panel expuesto tiene **una sola puerta**, y **nadie ha comprobado** que el procedimiento de recuperacion funcione. Las dos siguen en `KNOWN_LIMITATIONS.md` |
| D-66 | 2026-12-13 | **Los tokens de agente caducan a los 90 dias por defecto.** El operador puede elegir otro plazo, de 1 a 3650 dias, y puede marcar **no caducar**, pero solo tras confirmar una advertencia de seguridad que tambien se puede cancelar. Una rotacion reinicia el plazo. **Las cinco identidades que ya existen quedan sin caducidad**, porque caducarlas en la migracion las dejaria fuera sin avisar | Decision del owner, literal: «90 dias por defecto pero el usuario puede seleccionar mas o menos tiempo y una opcion (checkbox) de seleccionar no caducar con una advertencia de seguridad para confirmar la accion o cancelarlo». Consecuencia escrita: un token sin caducidad solo deja de servir si alguien lo revoca o lo rota a mano, asi que el panel lo muestra como «Never» en su propia columna en vez de dejar el hueco en blanco | Decision del owner |
| D-67 | 2026-12-14 | **Los agentes pueden archivar y desarchivar proyectos; completar y reabrir siguen siendo solo del owner, y borrar no se expone nunca.** ITFlow ofrece cinco operaciones de ciclo de vida de proyecto (`complete`, `reopen`, `archive`, `unarchive`, `delete`) y el MCP expone dos | Decision del owner: «si el cierre lo manejo yo pero las otras etapas no esta por demas dejar que se actualicen los agentes a menos q me digas lo contrario». El arquitecto objeto a `reopen` —reabrir deshace un cierre, y el cierre es suyo— y el owner acepto la objecion. Archivar es la etapa **reversible**, y por eso es la delegable: la pareja puede devolver el proyecto exactamente como estaba. `delete` no se expone en ninguna version | Decision del owner, con una objecion del arquitecto aceptada |
| D-68 | 2026-12-14 | **1.7 se instala en produccion sin snapshot previa.** Las tres migraciones de datos de 1.7 (007 caducidad, 008 permisos por herramienta y el arreglo del `agent_id` en la importacion) se aplican sin red de seguridad | Decision del owner tras preguntarle expresamente: eligio «instala sin snapshot». **Consecuencia escrita, que el arquitecto no decide sino anota:** el rollback entre 1.5 y posteriores no restaura la base (D-35, D-36), asi que si una migracion saliera mal no hay vuelta atras de los datos; quedarian el servicio en la version anterior y una base ya migrada | Decision del owner |

| D-69 | 2026-12-14 | **1.8.0 se instala en produccion, y tambien sin snapshot previa.** El owner escribio «instala 1.8»; la instalacion se hizo y 1.8 quedo cerrada con su criterio de salida medido contra el ITFlow real | La autorizacion de instalar es del owner y es explicita. Lo de la snapshot **no lo es**: el arquitecto aplico el criterio que el owner ya habia fijado en D-68 y no revoco, y lo anota como lo que es, una inferencia del arquitecto y no una decision nueva del owner. El riesgo real era menor que en 1.7: 1.8.0 **no trae ninguna migracion de datos**, el esquema sigue en `user_version` 9, asi que lo unico expuesto era el codigo y no los datos. El respaldo previo de la base si se tomo | Autorizacion del owner; el detalle de la snapshot, inferencia del arquitecto, anotada |
| D-70 | 2026-12-14 | **Las metricas se derivan de la tabla de auditoria; no hay contadores en memoria.** Y la linea de registro por llamada sale del mismo diccionario que escribe la fila de auditoria | Un contador vive en un proceso, se pone a cero al reiniciar y puede discrepar de la fila de la misma llamada; entonces el operador tiene dos numeros y ninguna verdad. El precio, dicho en voz alta: las metricas duran lo que la retencion de auditoria —400 dias— y ni un dia mas | Decision del arquitecto, sin consecuencias para el owner |
| D-71 | 2026-12-14 | **El paquete de diagnostico es una proyeccion explicita, campo a campo, y no un recorrido sobre `Settings`.** Un ajuste que guarda un secreto se reporta como `..._configured` y nunca como valor, prefijo ni longitud | Recorrer la dataclass significaria que el proximo campo que alguien anada aparece en el paquete por omision, y el proximo campo puede ser un secreto. Nombrarlos uno a uno significa que un campo nuevo esta ausente hasta que alguien decide que pertenece. El coste es mantenimiento: un campo nuevo que si deba salir hay que anadirlo a mano, y eso es deliberado | Decision del arquitecto |

| D-72 | 2026-12-14 | **El agente puede responder publicamente a cualquier ticket dentro de su alcance de cliente**, no solo a los que abrio el MCP | Decision del owner. Un agente que solo responde a lo que abrio es casi inutil en una mesa de servicio, porque la mayoria de los tickets los abre el cliente. El riesgo —contestar algo que no entiende— se acota con el permiso por herramienta de 1.7, que hay que conceder explicitamente, y con el limite de ritmo | Decision del owner |
| D-73 | 2026-12-14 | **El envio es autonomo: ninguna respuesta publica espera liberacion humana.** Confirma la decision del 2026-12-12 tomada para 1.4 | Decision del owner, reconfirmada cinco versiones despues y a proposito: entre medias aparecieron la caducidad de tokens, los permisos por herramienta y la auditoria por agente, que es el aparato que faltaba para sostenerla. **Consecuencia escrita:** `ticket_replies/create.php` llama al mismo `ticketMailReply(...)` que un agente humano y fija `ticket_first_response_at`, asi que una respuesta del agente **mueve metricas de SLA** del ticket | Decision del owner, reconfirmada |
| D-74 | 2026-12-14 | **La firma de divulgacion lleva solo el nombre de la empresa; no menciona que la redacto un asistente.** El servidor la anade siempre y el argumento no puede quitarla | Decision del owner, contra la propuesta del arquitecto, que era decir que la redacto un asistente supervisado. **Objecion registrada y no aceptada:** sin esa mencion, ni el cliente ni el owner pueden distinguir en el hilo una respuesta del agente de una suya, y la obligacion de informar de que hay IA detras esta empezando a ser exigible en varias jurisdicciones. El owner decide; queda escrito que se le dijo. Lo que si se conserva es la trazabilidad interna: cada respuesta sigue llevando su `MCP-REF` y su fila de auditoria | Decision del owner, con objecion del arquitecto registrada y no aceptada |
| D-75 | 2026-12-14 | **El agente lee y escribe articulos de base de conocimiento.** Pasa a ser autor de la documentacion propia de la empresa | Decision del owner, contra la recomendacion del arquitecto, que era solo lectura. **Objecion registrada y no aceptada:** un articulo mal escrito se propaga a cada respuesta futura que lo cite, y nadie revisa un articulo viejo. El owner decide con el riesgo delante. **Lo que el arquitecto acota por coherencia con decisiones ya tomadas, no por reabrir esta:** `kb_articles/delete.php` **no se expone nunca**, como ningun `delete` del proyecto, y archivar/desarchivar siguen el patron de D-67 —la etapa reversible es la delegable— | Decision del owner, con objecion registrada y no aceptada |
| D-76 | 2026-12-14 | **El limite de ritmo de respuestas publicas: una por ticket cada 10 minutos y 20 por cliente al dia, las dos configurables en el panel.** La firma es un campo del panel y **sin ella no se puede enviar** ninguna respuesta publica | Decision del arquitecto, por defecto y no por mandato: el owner no respondio a esta y son valores que se cambian en una pantalla. Que la firma sea obligatoria no es un defecto sino lo que exige D-74: si el servidor debe anadir una firma, el servidor no puede enviar sin tenerla, y adivinar el nombre de la empresa del owner seria peor que negarse | Decision del arquitecto; el owner la cambia en el panel cuando quiera |

## 11. Cierre

Requiere UAT aceptado, entregables de la sección 10 completos, errores críticos y altos resueltos, credenciales temporales revocadas y lecciones aprendidas registradas aquí. El owner cierra el proyecto en la UI de ITFlow.

### Lecciones aprendidas

**L-01 · Las pruebas no probaban lo instalado.** ERR-051 sobrevivio a 1079 pruebas, a `mypy
--strict`, a dos lanzamientos y a una instalacion en produccion, y murio en el primer minuto de
uso real con escritura habilitada. No faltaban pruebas: faltaba que probaran el cableado que
produccion usa. La suite construia un `OperationRunner` desnudo y produccion siempre envuelve con
`C15Runner`, y un `cast(Any, ...)` le quitaba a mypy la unica oportunidad de verlo. El arreglo que
importa no es el metodo que faltaba, es que el fixture ahora cablea como `__main__` y que una
prueba compara el protocolo completo contra cada implementacion.

**L-02 · Lo que parecia un defecto era configuracion, y lo que parecia configuracion era el
defecto mas grave.** El listado vacio de clientes, que abrio toda esta tanda, era alcance mal
puesto. Pero verificarlo descubrio ERR-049, ERR-050 y, al comprobar que el modo solo lectura
bloquea una escritura, ERR-051. La investigacion valio mucho mas que su conclusion.

**L-03 · Un silencio puede ser una garantia, y la respuesta correcta no es romperlo.** El primer
arreglo de ERR-049 agrego un aviso al listado y cuatro pruebas de garantias compartidas lo
rechazaron: la salida tiene que ser identica byte a byte exista o no una fila oculta. El
diagnostico se movio a `itflow_health`, que informa el alcance propio del llamante sin que el
listado insinue nada.

**L-04 · Reachable y authorized son hechos distintos.** ERR-050: ITFlow respondia, luego el health
decia sano, aunque hubiera rechazado cada lectura. Una clave vencida se leia como un ITFlow en
buen estado. Importa pronto: la API key en uso expira el 2026-12-31.

**L-05 · La atribucion en ITFlow no pasa por la identidad del MCP.** Medido en el log de ITFlow:
toda escritura aparece como el usuario dueno de la API key, y el nombre de la identidad MCP vive
solo en la auditoria del MCP. Son dos capas y hacen falta las dos. No es un defecto del servidor;
es una capa que la definicion nunca describio.

## Los tickets del roadmap 2.0 en ITFlow

Creados el 2026-12-13 en PRJ-1, uno por cada versión de [ROADMAP-2.0.md](ROADMAP-2.0.md) §4,
como pide su §6 («each requirement becomes a ticket/work package»).

| Versión | Ticket | Prioridad | Estado |
|---|---|---|---|
| 1.6.x · Base estable | **MST-17** | Alta | Cerrada y en producción (1.6.1) |
| 1.7 · Identidad y administración | **MST-18** | Alta | **En curso**: inventario hecho, paso 1 completado |
| 1.8 · Gestión de proyectos y WBS | **MST-19** | Media | No empezada |
| 1.9 · Mesa de servicio y conocimiento | **MST-20** | Media | No empezada |
| 1.10 · Credenciales seguras | **MST-21** | Alta | No empezada, hoy inerte a propósito |
| 1.11 · Colaboración entre agentes | **MST-22** | Media | No empezada |
| 1.12 · Operación empresarial | **MST-23** | Media | No empezada |
| 2.0 · Publicación comunitaria | **MST-24** | Baja | No empezada |

**Lo que no se duplicó.** MST-7 («1.4 — Respuestas públicas») y MST-4 («Seguridad y
credenciales») ya cubrían trabajo que ahora cae dentro de 1.9 y 1.10. Los tickets nuevos los
**referencian** en vez de volver a crearlos.

**Lo que falta, y lo tiene que hacer una persona.** El roadmap propone ocho fases de proyecto, y
hoy PRJ-1 tiene tres: «Definicion y Version 1.0», «Soporte 1.X y Pruebas» y «Desarrollo 1.5 GUI y
Mejoras». **Las fases son de solo lectura por la API**: se crean en la interfaz de ITFlow. Por eso
los ocho tickets quedaron **sin fase** en vez de meterse a la fuerza en una que no les toca. En
cuanto el owner cree las fases en la UI, los coloco en una pasada con `update_work_package`.

Es exactamente el caso que el roadmap previó: «have an authorized human create phases if the API
cannot». Documentado en vez de sustituido por un apaño.
