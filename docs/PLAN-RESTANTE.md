# Lo que queda hasta 2.0 — medido, no estimado

Versiones 1.10, 1.11, 1.12 y 2.0 del roadmap de producto 2.0. Fecha: **2026-12-14**.
Autor: arquitecto.

Este documento existe para que el owner vea el camino entero de una vez, con **todas las decisiones
que dependen de él reunidas en un sitio**, en lugar de descubrirlas una por versión. Cada fila dice
qué hay hoy, medido contra el código, y qué falta. Nada de lo que está aquí se ha construido.

Estado al 2026-12-14, tras la aprobación del owner: **1.8.0 en producción** y **1.8 cerrada** (su
criterio de salida, el proyecto representativo de punta a punta, se midió contra el ITFlow real ese
mismo día). Paso 1 de 1.9 hecho (37 herramientas), pasos 2 y 3 de 1.9 parados a la espera de las
cinco preguntas de `docs/PLAN-1.9.md`. 1.11 hecha y en `main`, todavía sin empaquetar.

---

## 1.10 — Credenciales seguras

El roadmap es explícito: **resolver S-22 antes de habilitar nada**.

| Entregable | Qué hay hoy | Qué falta |
|---|---|---|
| Herramientas de credenciales | `list_credentials`, `create_credential`, `update_credential` existen y están **inertes**: no se registran sin la contraseña de descifrado de ITFlow, que no está configurada | Nada que construir aquí; la decisión de encenderlas es del owner |
| Permiso por identidad | Desde 1.7 existe el estrechamiento por herramienta, que ya sirve para negar las tres a una identidad | Falta el nivel fino: **qué credenciales concretas**, no solo si puede llamar a la herramienta |
| Metadatos restringidos | La entidad `Credential` ya excluye `credential_password` y `credential_otp_secret`, y expone `has_otp` en vez del secreto | Falta acotar también los metadatos: hoy una identidad de solo lectura ve los metadatos de **todas** las credenciales de su cliente (S-22) |
| Denegar por defecto fuera de alcance | El alcance por cliente ya aplica | Falta el allowlist por credencial, que es lo que S-22 pide |
| Peticiones de acceso y aprobación | No existe | Todo |
| Auditoría de uso | Cada llamada queda auditada como cualquier otra | Falta distinguir «leyó el metadato» de «usó el secreto», que hoy no se puede porque no hay uso de secreto |
| Broker de ejecución controlada | No existe | Todo. Es la parte difícil y la que decide si 1.10 se puede cumplir |

**La pregunta que define la versión.** El criterio de salida pide que un agente **use** una
credencial autorizada sin recibir su valor. Eso exige un intermediario que ejecute la operación con
el secreto y devuelva solo el resultado. Si eso no es viable aquí, el propio roadmap acepta la
alternativa honesta: **dejar la función de uso de secretos apagada y documentar la limitación**. Mi
recomendación, escrita antes de empezar: dejarla apagada. Un broker que ejecuta cosas con secretos
es un servidor nuevo con su propia superficie de ataque, y este proyecto todavía no ha ensayado la
recuperación desde snapshot.

**Decisión del owner necesaria:** si se configura la contraseña de descifrado de ITFlow y para qué
primer conjunto de credenciales; y si se construye el broker o se documenta la limitación.

---

## 1.11 — Colaboración entre agentes

La versión con **menos decisiones pendientes** y la que más usa el owner de hecho, que ya corre
varios agentes a la vez.

| Entregable | Qué hay hoy | Qué falta |
|---|---|---|
| Contexto de proyecto consolidado | `get_project_wbs` desde 1.8, con topes y con las incoherencias declaradas | Nada |
| Reportar bloqueos | `report_blocker` | Nada |
| Pedir aprobaciones | `request_approval`, `get_approval_status` | Nada |
| Resumen de proyecto | `get_project_status`, `prepare_project_closure` | Nada |
| **Reclamar, soltar y traspasar** un paquete de trabajo | **Hecho** (1.11): `claim_work_package`, `release_work_package`, `handover_work_package`, `list_work_claims`, con caducidad de 1 a 1440 minutos | Nada |
| Evitar reclamaciones en conflicto | **Hecho**: una sola transacción serializada; el segundo agente recibe `conflict` | Nada |
| Reconciliación de operaciones | **Existe y está probada**: la tabla `operations` guarda estado por identidad y operación, y `outcome_unknown` se reconcilia reusando la misma clave | Nada |
| Control de duplicados **funcionales** entre agentes | **Hecho**, y sin confundirlo con la idempotencia técnica: `reserve` impide que la *misma* operación se ejecute dos veces, la reclamación impide que dos agentes hagan *lo mismo* con claves distintas. La tabla comparativa está en `docs/PLAN-1.11.md` | Nada |
| Panel: sesiones, reservas y operaciones pendientes | **Completo**: 1.7 trajo última actividad, recuento y denegaciones por identidad; 1.11 añade `GET /api/coordination` con las reclamaciones (las caducadas marcadas) y las operaciones en `pending` o `unknown` | Nada |

**Dónde vive una reclamación.** No en ITFlow: no hay campo donde ponerla sin inventar un uso nuevo
de `ticket_assigned_to`, que significa otra cosa y lo usan personas. Va en la base local, como las
operaciones, con caducidad y con el agente dueño. Eso significa que es verdad **solo dentro de este
servidor**, lo cual hay que decir en voz alta: un humano trabajando en la interfaz de ITFlow no verá
la reclamación.

**Sin decisiones del owner.** Se construyó entera el 2026-12-14; el plan y lo que deliberadamente no
hace están en `docs/PLAN-1.11.md`. Queda en `main`, **sin empaquetar ni instalar**: en producción
corre 1.8.0, y 1.11 se empaqueta cuando el owner lo decida.

---

## 1.12 — Operación empresarial

| Entregable | Qué hay hoy | Qué falta |
|---|---|---|
| Comprobaciones de salud y compatibilidad | `itflow_health`, `status` del instalador, `check-isolation.py`, y desde 1.8 el diagnóstico de capacidades en el panel | Poco |
| Copia y restauración | El instalador hace copia antes de cada upgrade y mantiene un objetivo de rollback | Falta la **restauración ensayada**, que sigue siendo el mayor riesgo abierto del proyecto |
| Migración y upgrade controlado | Hecho y medido: 20 de 20 ciclos con la unidad activa al final, 1,80 s de interrupción | Nada |
| Retención | Hecha: 30 días de resultados, 400 de auditoría | Nada |
| Registro estructurado y métricas | **Hechos el 2026-12-14** (`docs/PLAN-1.12.md`): una línea JSON por llamada con lista blanca de campos, y métricas derivadas de la propia auditoría | Nada |
| Exportación de auditoría | **Hecha el 2026-12-14**: CSV y JSON lines, con la descarga auditada | Nada |
| Paquete de diagnóstico sin secretos | **Hecho el 2026-12-14**: en el panel y en la consola, como proyección explícita campo a campo | Nada |
| Asistente de configuración | No existe | Va detrás de la decisión de Docker: configurar el despliegue equivocado es trabajo tirado |
| Docker y Compose como despliegue portátil primario | **No existe**: hoy el despliegue es LXC de Proxmox con un instalador propio | Es el entregable más grande de 1.12 y cambia la forma de instalar |
| Debian/Ubuntu nativo y LXC documentado | Hecho | Nada |

**Lo que de verdad decide esta versión** no es Docker: es la **restauración ensayada**. El proyecto
lleva desde 1.6 anotando que nadie ha ejercitado la recuperación desde snapshot con reconciliación
de escrituras remotas posteriores, y el criterio de salida de 1.12 lo exige explícitamente. Mientras
eso no se haga, «un administrador independiente puede recuperar» es una afirmación sin medir.

**Decisión del owner necesaria:** si Docker pasa a ser el camino primario —lo que implica mantener
dos formas de instalar durante un tiempo— y cuándo se abre la ventana para el ensayo de
restauración, que requiere tocar producción.

---

## 2.0 — Publicación comunitaria y diseño final

| Entregable | Qué hay hoy | Qué falta |
|---|---|---|
| Documentación para terceros | `docs/ESTADO-ACTUAL.md` se escribió justo para eso, y hay 30 documentos más | Falta el recorte: casi todo está escrito para el owner y para mí, no para un desconocido |
| Licencia y gobierno del repositorio | El repositorio es **privado** | Decisión del owner: si se publica, con qué licencia y qué queda fuera |
| Diseño final de la interfaz | El panel es funcional y feo a propósito | Trabajo de diseño real |
| Segunda barrera del panel | Movida a 2.0 por D-65, con Cloudflare Access como opción probable | Decisión y trabajo |
| Recuperación con segundo administrador | Pendiente desde el paso 7 de 1.7 | Decisión del owner: **quién es esa persona** |

**Lo que hay que mirar antes de publicar nada.** El repositorio contiene mediciones hechas contra la
instalación real del owner: rutas, nombres de host, identificadores de cliente y la estructura de su
ITFlow. Publicar exige una pasada de limpieza que hoy nadie ha hecho, y es un trabajo de revisión
línea a línea, no un `.gitignore`.

---

## Resumen: todo lo que depende del owner, en una lista

1. ~~**1.8**: ¿se instala 1.8.0 en producción?~~ **Resuelto el 2026-12-14:** instalada y 1.8 cerrada.
2. **1.9**: las cinco preguntas de `docs/PLAN-1.9.md` sobre la respuesta pública al cliente.
3. **1.7, paso 7**: quién es el segundo administrador del panel.
4. **1.10**: ¿se configura la contraseña de descifrado de ITFlow, y para qué credenciales?
5. **1.10**: ¿broker de ejecución, o se documenta la limitación? (Mi recomendación: documentarla.)
6. **1.12**: ventana para el **ensayo de restauración**. Es el mayor riesgo abierto del proyecto.
7. **1.12**: ¿Docker como despliegue primario?
8. **2.0**: ¿se publica el repositorio? Con qué licencia y tras qué limpieza.
9. **Transversal**: la ventana de prueba contra el ITFlow real que arrastra 1.9, y la de agentes
   concurrentes que arrastra 1.11.

**Lo que puedo hacer sin preguntar nada: ya no queda nada.** 1.11 está hecha, y de 1.12 están
hechos los cuatro entregables que no necesitaban decisión suya —registro estructurado, métricas,
exportación de auditoría y paquete de diagnóstico—. Todo lo que sigue hasta 2.0 depende de uno de
los ocho puntos de arriba.
