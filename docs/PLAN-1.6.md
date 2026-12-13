# 1.6.x — Análisis de brechas y plan de estabilización

**Fecha:** 2026-12-13 · **Base:** `main` en `f31381a`, versión de fuente **1.6.0**, producción **1.5.0**
**Encargo:** [ROADMAP-2.0.md](ROADMAP-2.0.md) §6 — «The first assignment is the 1.6.x gap analysis
and stabilization plan».

Este documento no cambia el roadmap. Lo traduce a lo que falta, medido, y propone el orden.

---

## 1. Lo primero, porque cambia la decisión

**El 1.6.0 que está empaquetado no cumple los criterios de salida que el propio roadmap le pone
a 1.6.x.** Está empaquetado y verificado, cierra ERR-060 y ERR-061 y trae las tres pantallas del
panel, pero de los diez entregables de 1.6.x cumple dos.

Eso no lo hace malo: es estrictamente mejor que el 1.5.0 que corre hoy, no toca el esquema de base
y no cambia nada para los agentes. Lo que no es, es *la versión 1.6.x aceptada*. Son dos cosas
distintas y conviene no confundirlas al instalar.

---

## 2. Inventario de 1.6.x, entregable por entregable

| # | Entregable del roadmap | Estado | Evidencia o brecha |
|---|---|---|---|
| 1 | Resolver ERR-062 | **Falta** | `admin-create` sigue exigiendo el servicio detenido; el mensaje sigue sin decirlo |
| 2 | Validar los arreglos de ERR-060 y ERR-061 | **Parcial** | Corregidos y con prueba en `tests/deploy/`; **no validados en producción**, porque 1.6.0 no está instalado |
| 3 | Evidencia formal A01–A18 | **Falta** | `UAT-CHECKLIST.md` tiene 6 casillas marcadas `[x]` con la **línea de evidencia en blanco**. El propio roadmap lo prohíbe: «Do not mark skipped or unmeasured criteria as passed» |
| 4 | Reconciliar estados obsoletos uno por uno | **Falta** | 11 entradas: ERR-008, ERR-012, ERR-025 («En corrección») y ERR-033–ERR-040 («Encargado en la ronda 7/8/9/10»). Rondas que terminaron hace días |
| 5 | Mapear los criterios G del panel a pruebas | **Falta** | Medido: `grep` de `G01`–`G30` sobre `tests/` devuelve **cero** coincidencias. La trazabilidad de los 30 criterios del panel no existe en el código de prueba |
| 6 | Pruebas en navegador real | **Falta** | `tests/panel/test_panel_ui.py` es **una** prueba contra un DOM falso (`panel_ui_harness.cjs`). Puede pasar con la página real rota |
| 7 | Mejorar listas, formularios, validación y mensajes | **Parcial** | La auditoría ya es tabla con búsqueda servidor y paginación (1.6.0). Falta ordenación, estados vacíos, operación por teclado y responsive práctico, que el roadmap §3 exige a toda versión |
| 8 | Validar concurrencia de escritura, reserva/auditoría atómica, resultados inciertos, techos de entorno, separación de autenticación, migración desde 1.5.0 | **Parcial** | Hay pruebas automáticas de todo eso en simulación. **No hay** validación con dos agentes concurrentes reales contra producción, que es lo que pide el criterio |
| 9 | Recuperación desde snapshot con reconciliación antes de reanudar escrituras | **Falta** | Nunca se ha ejercitado. RG08 lo exige. Es la brecha más seria de la lista: no sabemos si el procedimiento funciona |
| 10 | Segunda barrera de acceso a la administración expuesta; documentar IP del proxy y comportamiento del límite de intentos | **Parcial** | S-23 documenta el problema y nombra Cloudflare Access como mitigación. **No está puesta.** Hoy el panel expuesto tiene una sola puerta |
| 11 | Mantener inertes las herramientas de credenciales | **Cumplido** | Medido: el registro vivo publica 26 de 29 herramientas; las tres de credenciales no se registran sin la contraseña de descifrado |

**Resumen: 2 cumplidos, 4 parciales, 5 faltantes.**

## 3. Puertas de versión (RG01–RG16) para 1.6.x

| Puerta | Estado | Nota |
|---|---|---|
| RG01 alcance documentado | Cumple | este documento y el roadmap |
| RG02 criterios aprobados antes de implementar | **Falta** | los de 1.6.x no están aprobados; se aprueban con este documento |
| RG03 pruebas ejecutadas, fallos y omisiones declarados | Cumple | medido hoy: **1180 pasan, 17 se omiten**, todas las omisiones por ser POSIX en un host Windows |
| RG04 regresión | Cumple | la suite cubre lo anterior |
| RG05 seguridad, autorización, integridad | Parcial | en simulación sí; en producción con concurrencia real no |
| RG06 instalación limpia | Parcial | validada en 1.5.0, no reejecutada en 1.6.0 |
| RG07 upgrade desde la versión anterior | **Falta para 1.6.0** | es exactamente lo que se decide ahora |
| RG08 recuperación ejercitada | **Falta** | entregable 9 |
| RG09 documentación y esquemas al día | Cumple | `MCP_TOOLS.md` volcado del registro vivo |
| RG10 registro de defectos reconciliado | **Falta** | entregable 4 |
| RG11 limitaciones documentadas | Cumple | `KNOWN_LIMITATIONS.md` |
| RG12 paquete, instalador, notas, recuperación | Parcial | el paquete existe; las instrucciones de recuperación no están probadas |
| RG13 aceptación del owner y aprobación de despliegue | **Pendiente del owner** | |
| RG14 evidencia en ITFlow o enlazada | Parcial | los tickets se mantienen; A01–A18 no |
| RG15 compatibilidad con la API oficial de ITFlow | Cumple | `ITFLOW_API_MAPPING.md`, sin endpoints internos |
| RG16 aceptación de GUI en navegador real | **Falta** | entregable 6 |

## 4. Lo que el roadmap añade y no estaba en nuestra definición

Tres cosas que no teníamos escritas y ahora son obligatorias **en todas las versiones**:

1. **Independencia de Miautrix** (§2): sin dominio, IP, Cloudflare ni puerto fijos obligatorios.
   Hoy el runbook y el instalador asumen el túnel de Cloudflare como camino normal. No es un
   defecto de código —el servidor no lo exige— pero sí de documentación e instalador.
2. **Docker/Compose como despliegue portátil primario** (1.12). Hoy solo hay LXC Debian.
   Es trabajo de 1.12, pero conviene no escribir nada que lo impida.
3. **ID de agente estable, independiente de Claude/Codex/modelo** (1.7). Hoy la identidad es un
   nombre elegido a mano. Hay que definirlo antes de empezar 1.7.

## 5. Plan propuesto

Dos tramos, porque mezclarlos retrasa lo que ya está hecho.

**Tramo A — instalar 1.6.0 como está (decisión del owner).**
Cierra ERR-060 y ERR-061 en producción y pone las tres pantallas. Sin cambio de esquema, sin
cambio para los agentes, sin dependencias nuevas. Riesgo: el de siempre, sin rollback por D-36,
así que exige snapshot de Proxmox antes. Al instalarlo se cumple RG07 y se valida el entregable 2.

**Tramo B — cerrar 1.6.x y publicarlo como 1.6.1, en este orden:**

| Orden | Trabajo | Por qué va aquí |
|---|---|---|
| B1 | Reconciliar los 11 estados obsoletos del registro, uno por uno | Barato, y sin él el revisor externo no sabe qué está roto de verdad |
| B2 | Rellenar A01–A18 con evidencia real, y desmarcar lo que no la tenga | Lo mismo: hoy el checklist afirma más de lo que midió |
| B3 | Arreglar ERR-062: que `admin-create` diga «detenga el servicio» | Pequeño y visible |
| B4 | Mapear G01–G30 a pruebas, renombrando las de la ronda 3 para que lleven el ID | Habilita RG16 |
| B5 | Pruebas en navegador real del panel | La brecha de calidad más grande del panel |
| B6 | Ejercitar la recuperación desde snapshot con reconciliación | La brecha de riesgo más grande del sistema |
| B7 | Segunda barrera delante del panel expuesto | Decisión del owner primero (Cloudflare Access u otra) |
| B8 | Usabilidad de listas y formularios según §3 | Lo último, porque no bloquea nada |

B6 y B7 necesitan decisión del owner antes de empezar. B1–B5 no.

## 6. Decisiones que el owner tiene que tomar para seguir

| | Decisión | Bloquea |
|---|---|---|
| 1 | ¿Se instala 1.6.0 ahora, o se espera a 1.6.1 con 1.6.x cerrado? | Tramo A |
| 2 | ¿Qué segunda barrera delante del panel? Cloudflare Access es una opción, no la única | B7 |
| 3 | ¿Se acepta ejercitar la recuperación sobre producción con snapshot, o se monta un LXC de ensayo? | B6 |
| 4 | ¿Cuántos administradores del panel? | 1.7 |
| 5 | Credenciales: conjunto inicial y política fuera de lista | 1.10, hoy inerte |

Las decisiones 4 y 5 ya estaban abiertas; el roadmap las ratifica en §7 y pide explícitamente no
darlas por aprobadas.
