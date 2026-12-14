# 1.6.x — Análisis de brechas y plan de estabilización

**Fecha:** 2026-12-13 · **Base:** `main` en `f31381a`, versión de fuente **1.6.0**, producción **1.5.0**
**Encargo:** [ROADMAP-2.0.md](ROADMAP-2.0.md) §6 — «The first assignment is the 1.6.x gap analysis
and stabilization plan».

Este documento no cambia el roadmap. Lo traduce a lo que falta, medido, y propone el orden.

---

## 1. Lo primero, porque cambia la decisión

**El 1.6.0 que estaba empaquetado no debe instalarse.** No solo porque cumplia dos de los once
entregables que el roadmap le exige a 1.6.x —eso se ha cerrado— sino porque **lleva una regresion
propia**: ERR-064, descubierta el mismo dia por la primera prueba en navegador real. En 1.6.0 una
contrasena equivocada deja la pagina de ingreso muda y lanza una excepcion en el navegador.

Habria salido a produccion. Ninguna lectura del codigo la vio, ni la mia; la vio un navegador de
verdad a los diez segundos de existir. Esa es, exactamente, la razon por la que el roadmap pide
navegador real y no un DOM simulado.

Lo que hay que instalar es **1.6.1**, con ERR-064 cerrado.

## 2. Inventario de 1.6.x, entregable por entregable

| # | Entregable del roadmap | Estado | Evidencia o brecha |
|---|---|---|---|
| 1 | Resolver ERR-062 | **Hecho** (2026-12-13) | `admin-create` ya nombra la causa y da los tres comandos. Fijado por `test_admin_create_names_the_running_service_when_the_database_is_locked` |
| 2 | Validar los arreglos de ERR-060 y ERR-061 | **Parcial** | Corregidos y con prueba en `tests/deploy/`; **no validados en producción**, porque 1.6.0 no está instalado |
| 3 | Evidencia formal A01–A18 | **Hecho** (2026-12-13) | `UAT-CHECKLIST.md` reescrito: cada criterio separa la mitad de simulacion de la de produccion, con la prueba o el registro que lo respalda. Recuento honesto: **18 de 18 en simulacion, 2 de 18 en produccion**, G5 saltado y G6 sin firmar |
| 4 | Reconciliar estados obsoletos uno por uno | **Hecho** (2026-12-13) | Las 11 entradas reconciliadas contra el codigo, con linea citada en cada una. Nueve resueltas, una aceptada con su mecanismo acotado (ERR-037), una superada por diseno (la mitad de rollback de ERR-008). `grep` de «En corrección» y «Encargado en la ronda» sobre el registro: **cero** |
| 5 | Mapear los criterios G del panel a pruebas | **Hecho** (2026-12-13) | `tests/panel/test_gui_criteria_traceability.py` mapea los 30 criterios a las pruebas que los miden y **comprueba que cada prueba citada existe**, asi que la tabla no puede quedarse obsoleta. 33 casos, todos en verde |
| 6 | Pruebas en navegador real | **Hecho** (2026-12-13) | `tests/panel/test_panel_browser.py`: 6 pruebas que levantan la aplicacion real en un oyente real y la manejan con Chromium. **Encontraron ERR-064 a la primera**, una regresion de 1.6.0 que habria salido a produccion |
| 7 | Mejorar listas, formularios, validación y mensajes | **Parcial** | La auditoría ya es tabla con búsqueda servidor y paginación (1.6.0). Falta ordenación, estados vacíos, operación por teclado y responsive práctico, que el roadmap §3 exige a toda versión |
| 8 | Validar concurrencia de escritura, reserva/auditoría atómica, resultados inciertos, techos de entorno, separación de autenticación, migración desde 1.5.0 | **Parcial** | Hay pruebas automáticas de todo eso en simulación. **No hay** validación con dos agentes concurrentes reales contra producción, que es lo que pide el criterio |
| 9 | Recuperación desde snapshot con reconciliación antes de reanudar escrituras | **Movido a 2.0** por D-65 | Decision del owner. Sigue siendo la brecha de riesgo mas seria y sigue escrita: **nadie ha comprobado** que el procedimiento funcione |
| 10 | Segunda barrera de acceso a la administración expuesta | **Movido a 2.0** por D-65 | Decision del owner. S-23 documenta el problema y queda abierto: hasta 2.0 el panel expuesto tiene **una sola puerta** |
| 11 | Mantener inertes las herramientas de credenciales | **Cumplido** | Medido: el registro vivo publica 26 de 29 herramientas; las tres de credenciales no se registran sin la contraseña de descifrado |

**Resumen al cerrar B1–B5 el 2026-12-13: 7 cumplidos, 2 parciales, 2 movidos a 2.0 por el owner.**

### Correccion de una medicion mia

El 2026-12-13, en la primera version de este documento, escribi que `grep` de `G01`–`G30` sobre
`tests/` devolvia **cero** coincidencias. Era mi error: busque en mayusculas y las pruebas llevaban
el identificador en minusculas (`test_g07_...`). Quince de los treinta criterios ya estaban mapeados.
Lo que faltaba de verdad era la trazabilidad de los **otros quince** y que el mapa no pudiera
quedarse obsoleto, y eso es lo que ahora hace `test_gui_criteria_traceability.py`.

## 3. Puertas de versión (RG01–RG16) para 1.6.x

| Puerta | Estado | Nota |
|---|---|---|
| RG01 alcance documentado | Cumple | este documento y el roadmap |
| RG02 criterios aprobados antes de implementar | Cumple | aprobados con este documento y con D-64 |
| RG03 pruebas ejecutadas, fallos y omisiones declarados | Cumple | medido tras B1–B5: **1220 pasan, 17 se omiten**, las mismas 17 de antes, todas por ser POSIX en un host Windows. **Ninguna omision nueva** pese a anadir 40 pruebas |
| RG04 regresión | Cumple | la suite cubre lo anterior |
| RG05 seguridad, autorización, integridad | Parcial | en simulación sí; en producción con concurrencia real no |
| RG06 instalación limpia | Parcial | validada en 1.5.0, no reejecutada en 1.6.0 |
| RG07 upgrade desde la versión anterior | Cumple | upgrade 1.5.0 → 1.6.1 ejecutado en produccion el 2026-12-13, salida 0, servicio activo y sano, datos intactos |
| RG08 recuperación ejercitada | **Movido a 2.0** | D-65, decision del owner. Es la excepcion documentada que exige la seccion 5 del roadmap |
| RG09 documentación y esquemas al día | Cumple | `MCP_TOOLS.md` volcado del registro vivo |
| RG10 registro de defectos reconciliado | Cumple | 64 entradas, ninguna con estado de una ronda pasada |
| RG11 limitaciones documentadas | Cumple | `KNOWN_LIMITATIONS.md` |
| RG12 paquete, instalador, notas, recuperación | Parcial | el paquete existe; las instrucciones de recuperación no están probadas |
| RG13 aceptación del owner y aprobación de despliegue | **Pendiente del owner** | |
| RG14 evidencia en ITFlow o enlazada | Parcial | nota interna 90 en MST-3 del 2026-12-13; la evidencia A01–A18 de produccion sigue sin levantarse |
| RG15 compatibilidad con la API oficial de ITFlow | Cumple | `ITFLOW_API_MAPPING.md`, sin endpoints internos |
| RG16 aceptación de GUI en navegador real | Cumple en simulacion | 6 pruebas en Chromium real. Falta la aceptacion visual del owner sobre el panel instalado |

## 4. Lo que el roadmap añade y no estaba en nuestra definición

Tres cosas que no teníamos escritas y ahora son obligatorias **en todas las versiones**:

1. **Independencia de Miautrix** (§2): sin dominio, IP, Cloudflare ni puerto fijos obligatorios.
   Hoy el runbook y el instalador asumen el túnel de Cloudflare como camino normal. No es un
   defecto de código —el servidor no lo exige— pero sí de documentación e instalador.
2. **Docker/Compose como despliegue portátil primario** (1.12). Hoy solo hay LXC Debian.
   Es trabajo de 1.12, pero conviene no escribir nada que lo impida.
3. **ID de agente estable, independiente de Claude/Codex/modelo** (1.7). Hoy la identidad es un
   nombre elegido a mano. Hay que definirlo antes de empezar 1.7.

## 5. Lo hecho y lo que queda

**Cerrado el 2026-12-13, con las cuatro comprobaciones medidas por el arquitecto:**
`pytest` **1220 aprobadas, 17 omitidas**; `ruff check` 0; `ruff format --check` 0 sobre 100
ficheros; `mypy --strict` 0 sobre 27 ficheros.

| | Trabajo | Resultado |
|---|---|---|
| B1 | Reconciliar los 11 estados obsoletos | Hecho, con linea de codigo citada entrada por entrada |
| B2 | Rellenar A01–A18 y desmarcar lo que no tenga evidencia | Hecho. LAN-1b desmarcada, G5 marcado como saltado |
| B3 | ERR-062: que `admin-create` diga «detenga el servicio» | Hecho, con prueba de regresion |
| B4 | Mapear G01–G30 a pruebas | Hecho, como prueba ejecutable en vez de tabla |
| B5 | Pruebas en navegador real | Hecho: 6 en Chromium. **Encontraron ERR-064** |
| — | ERR-064, regresion de 1.6.0 descubierta por B5 | Arreglado y fijado |

**Hecho el 2026-12-13, despues de B1–B5:**

| Orden | Trabajo | Por qué |
|---|---|---|
| C1 | ~~Volver a medir LAN-1b~~ | **Hecho, y falla.** Devuelve 200 en vez del codigo 60: la raiz Origin de Cloudflare quedo en el almacen del sistema del LXC. Registrado como **S-24**. Nada del MCP la necesita; quitarla es un cambio en el servidor del owner y espera su visto bueno |
| C2 | ~~Empaquetar **1.6.1**~~ | **Hecho**, 39/39 huellas con salida 0 |
| C3 | ~~Aprobacion del owner y snapshot~~ | **Hecho e instalado el 2026-12-13**, `release-fafe483431e36831`, sin desviacion de procedimiento. Registro en `INSTALL-APPROVAL.md` |
| C4 | Decidir si se retira la raiz Origin del almacen del sistema (S-24) | No bloquea el upgrade; es higiene de confianza en produccion |

**Movido a 2.0 por D-65:** el ensayo de recuperacion (RG08) y la segunda barrera del panel.

**Para 1.8 en adelante, sin bloquear nada ahora:** mejoras de usabilidad de la §3 del roadmap
—ordenacion, estados vacios, operacion por teclado, responsive— y la validacion de concurrencia
de escritura con dos agentes reales.

## 6. Decisiones que el owner tiene que tomar para seguir

| | Decisión | Bloquea |
|---|---|---|
| 1 | ~~¿Se instala 1.6.0 ahora?~~ | **Resuelto**: no. Se cierra 1.6.x primero, y ERR-064 lo confirma |
| 2 | ~~¿Qué segunda barrera delante del panel?~~ | **Resuelto**: movido a 2.0, Cloudflare como opcion probable (D-65) |
| 3 | ~~¿Dónde se ensaya la recuperación?~~ | **Resuelto**: movido a 2.0 (D-65) |
| 4 | Aprobar la instalacion de **1.6.1** y tomar la snapshot | el unico bloqueo que queda para instalar |
| 5 | ¿Cuántos administradores del panel? | 1.7 |
| 6 | ¿Qué ID de agente estable, independiente de Claude/Codex/modelo? | **1.7, hay que decidirlo antes de empezar** |
| 7 | Credenciales: conjunto inicial y política fuera de lista | 1.10, hoy inerte |

Las decisiones 4 y 5 ya estaban abiertas; el roadmap las ratifica en §7 y pide explícitamente no
darlas por aprobadas.
