# Estado del Miautrix ITFlow MCP — definición para revisión externa

Fecha: **2026-12-14**. Escrito por el arquitecto del proyecto para que una persona de fuera pueda
juzgarlo sin leer 71 decisiones y 68 defectos. Dice lo que hay, lo que no hay a propósito, lo que
está roto y lo que nadie ha comprobado todavía. Donde una afirmación está medida, lo dice; donde no,
también.

## Actualización operativa del 2026-12-16

Producción ejecuta **1.10.0** (release `cf8333295282bcc0`, esquema SQLite 12).
Incluye los hitos funcionales de 1.11 y 1.12. Las cifras y afirmaciones del informe
del 14 de diciembre que siguen son evidencia histórica.

| Área | Capacidades vigentes |
|---|---|
| Mesa de servicio | Consultar clientes, inventario autorizado, proyectos, tickets y tareas; gestionar paquetes de trabajo, notas internas, bloqueos y solicitudes de aprobación según los permisos. |
| Respuestas y conocimiento | Leer respuestas públicas; preparar envíos con firma, límites y protección contra bucles cuando se autoricen. El envío público está desactivado por defecto. Leer KB y gestionar artículos con permisos globales explícitos por herramienta. |
| Coordinación | Reclamar, transferir, liberar y listar trabajo local entre agentes; ver reclamaciones y operaciones pendientes desde el panel. |
| Identidades | Alta, rotación y revocación de tokens MCP; entrega de la clave al crear o rotar mediante un diálogo de una sola visualización. |
| Credenciales | Solicitudes auditadas de metadatos y control por cliente y credencial. La aprobación requiere comprobar el cliente propietario; el uso de secretos sigue desactivado. |
| Operación | Registro estructurado, métricas, exportación de auditoría y diagnóstico sin secretos. Respaldo SQLite y recuperación desde snapshot ensayados en un clon LXC. |

1.11 se verificó con dos sesiones MCP y un upstream simulado. La reconciliación
tras el reinicio también se probó con ITFlow simulado. El clon quedó saludable con
la base íntegra en esquema 12 tras restaurar y ajustar la red. Se mantiene LXC
nativo sin Docker. El trabajo de **2.0 queda pendiente**. Véase
[el roadmap actualizado](PLAN-RESTANTE.md).

---

## 1. Qué es

Un servidor MCP en Python que da a agentes de IA —Claude Code y Codex— acceso **acotado y auditado**
a ITFlow, el sistema de tickets y proyectos de la empresa. El agente nunca habla con ITFlow
directamente: pide una operación, el servidor decide si la identidad que llama puede hacerla, la
ejecuta y la registra.

**16.412** líneas de Python en `src/` (contadas el 2026-12-14), **41 herramientas MCP** desde 1.11, 1.471 pruebas automáticas.

## 2. Qué está instalado ahora mismo

| | |
|---|---|
| Versión en producción | **1.8.0**, instalada el 2026-12-14 sin snapshot previo (D-68), `release-bd5ef4a862360f48`; servicio activo, `health=healthy`, aislamiento verificado |
| Versión en `main` | **1.11**, verificada; empaquetada todavía no. 1.9 paso 1 y 1.11 están en `main` por encima de la 1.8.0 instalada |
| Dónde | LXC en Proxmox, detrás de un túnel de Cloudflare |
| Transporte | HTTP con TLS, token Bearer por identidad |
| Escrituras | **habilitadas** |
| Panel de administración | **encendido**, un administrador |
| Observabilidad | 1.12 añadió registro estructurado, métricas, exportación de auditoría y paquete de diagnóstico; **está en `main`, no en producción** |
| Herramientas de credenciales | instaladas pero **inertes**: falta configurar la contraseña de descifrado |

## 3. Cómo decide, que es lo único que de verdad hay que revisar

Cada llamada pasa por la misma tubería, en este orden y sin atajos:

**identidad → permiso de herramienta → búsqueda de operación → `prepare` → alcance → `precheck` →
reserva → POST → relectura → auditoría**

Tres invariantes que sostienen todo lo demás:

1. **Un POST a ITFlow nunca se reintenta.** Si el resultado es incierto, se devuelve incierto. La
   alternativa —reintentar— duplica tickets y horas en un sistema de facturación.
2. **La reserva y su registro de auditoría se escriben en la misma transacción, antes del POST.**
   Una escritura no empieza si no se pudo registrar que iba a empezar.
3. **Los techos vienen del entorno, no de la base.** Solo lectura, listas de clientes y proyectos y
   redes admitidas se leen de ficheros en cada arranque; lo que el panel guarde solo puede ser un
   subconjunto. Un panel comprometido no puede concederse permisos.

Roles: `reader` < `executor` < `orchestrator` < `owner`. `MUTATION_MIN_ROLE` en `models.py` es la
única fuente de verdad sobre qué rol hace falta para mutar.

## 4. Lo que no hace, a propósito

| No hace | Por qué |
|---|---|
| El panel **no crea administradores** | Es la acción con la que un panel comprometido se multiplica. El único camino es el instalador, por SSH (D-60) |
| El panel **no reinicia el servicio** | Exigiría privilegios que el usuario del servicio no tiene; dárselos convierte un panel comprometido en ejecución como root. En su lugar, recarga en caliente |
| El panel **no muestra contenido de ITFlow** | Elimina el riesgo de renderizar texto de clientes en una interfaz expuesta (D-41) |
| **1.5 en adelante no tiene rollback** | El instalador rechaza volver por debajo de 1.5: una base migrada no la entiende una versión anterior (D-36). La red es la snapshot de Proxmox más emitir tokens nuevos |
| El modelo **nunca recibe un secreto de credencial** | Las entidades no declaran esos campos y el servidor los descarta antes de construir el resultado |

## 5. Defectos abiertos

### Abierto y confirmado

| ID | Qué pasa | Impacto |
|---|---|---|
| **ERR-062** | `admin-create` exige el servicio detenido, porque la base lleva un `flock` exclusivo mientras el proceso vive. El mensaje no lo dice | Operativo. El runbook ya lo explica; el mensaje sigue mal |

### Riesgos de seguridad abiertos, aceptados y escritos

| ID | Riesgo | Estado |
|---|---|---|
| **S-22** | En ITFlow una credencial pertenece a un cliente y a nada más fino, así que una identidad acotada a un proyecto, o de solo lectura, ve los metadatos de **todas** las credenciales de su cliente | **Sin mitigar.** Hoy inerte porque las herramientas no están configuradas. La salida propuesta es una bandera por identidad; falta decisión |
| **S-23** | Detrás del túnel, todas las peticiones llegan de una misma dirección: el bloqueo de 5 intentos **por dirección** se vuelve un contador global y la auditoría registra el túnel, no el origen | Consecuencia aceptada del diseño acordado. El bloqueo **por usuario** sigue siendo efectivo. Mitigación disponible: Cloudflare Access |
| **S-16** | Documentado y aceptado; no afecta a Claude Code ni a Codex | Aceptado |
| **ERR-032** | El puerto 8765 está fijado en el despliegue documentado | Acotado |

### Cerrados hoy, sin instalar todavía

**ERR-060** (`status` anunciaba un rollback que el instalador rechaza) y **ERR-061** (`admin-create`
ocultaba a root la causa de su fallo) están corregidos en **1.6.0**, que no está instalada.

## 6. Lo que nadie ha comprobado, y es donde un revisor externo rinde más

Esto es deuda de evidencia, no de código. Son las zonas donde el proyecto afirma más de lo que ha
medido.

1. **La aceptación formal A01–A18 nunca se rellenó.** `docs/UAT-CHECKLIST.md` está casi vacío. El
   sistema funciona en producción, pero la aceptación de 1.0.x no tiene evidencia escrita.
2. **Trazabilidad de los criterios del panel.** G01–G06, G09, G10, G17, G18, G26–G28 y G30 están
   cubiertos por pruebas cuyos nombres **no llevan el ID del criterio**. No se puede ir del criterio
   a la prueba sin leer el fichero entero. Los demás sí están mapeados uno a uno.
3. **Las pruebas de interfaz valen menos de lo que parecen.** Corren `panel.js` contra un DOM falso
   escrito a mano y **se omiten en silencio si Node no está instalado**. Miden la lógica del guion,
   no que la página se monte en un navegador real.
4. **El estado del registro de defectos está obsoleto.** De 63 entradas, una docena dice «En
   corrección» o «Encargado en la ronda N» para rondas que ya ocurrieron: ERR-008, ERR-012, ERR-025 y
   ERR-033 a ERR-040. Casi con seguridad están resueltas —el sistema instala, actualiza y corre— pero
   **nadie lo verificó entrada por entrada**, así que hoy el documento no sirve para responder «¿qué
   está abierto?». No las doy por cerradas aquí porque declararlo sin comprobarlo sería exactamente
   el error que este documento intenta evitar.
5. **Un solo administrador y una sola persona.** No hay segunda persona que pueda entrar al panel si
   el owner pierde el acceso, y no hay recuperación por correo a propósito.
6. **La restauración nunca se ha ensayado.** Es el mayor riesgo abierto del proyecto y lo ha sido
   desde 1.6. El instalador hace copia antes de cada upgrade y mantiene un objetivo de rollback,
   pero nadie ha ejercitado la recuperación desde snapshot con reconciliación de las escrituras
   remotas posteriores. Mientras no se haga, «un administrador independiente puede recuperar» es
   una afirmación sin medir. 1.12 construyó el paquete de diagnóstico que esa persona necesitaría;
   el ensayo en sí requiere una ventana del owner.

## 7. Decisiones que esperan al owner

| # | Pregunta | Recomendación |
|---|---|---|
| 1 | ¿Cloudflare Access delante del panel? | **Sí.** Hoy la única barrera es una contraseña, y S-23 dice que el bloqueo por dirección no distingue atacantes |
| 2 | ¿Se cierra MST-3 sin rellenar la evidencia A01–A18? | **No cerrarlo sin medir** |
| 3 | S-22: ¿bandera de credenciales por identidad? | **Sí**, antes de configurar la contraseña de descifrado |
| 4 | De las 11 credenciales del vault, ¿cuáles el primer día? | — |
| 5 | Fuera de esa lista, ¿rechazo o solicitud de aprobación? | — |
| 6 | ¿Cuentas de servicio propias del agente en ITFlow? | — |
| 7 | Respuestas públicas (1.4): límites por ticket y por cliente | — |
| 8 | ¿Puede el agente responder en un ticket que no abrió? | — |
| 9 | ¿Firma al pie diciendo que lo escribió un agente? | **Sí** |
| 10 | ¿Cuántos administradores del panel? | **Más de uno** |
| 11 | Certificado de origen emitido hasta **2041** | Reemitir a 2 años |

## 8. Qué le pediría yo a un revisor externo

En este orden, porque es el orden en que un fallo cuesta caro:

1. **La tubería de escritura.** ¿La reserva, la auditoría y el no-reintento se sostienen bajo
   concurrencia y bajo corte de red? Es lo único que puede duplicar datos de facturación.
2. **Los techos del panel.** ¿Hay alguna ruta por la que el panel se conceda más de lo que el
   entorno permite? El validador del arranque es el mismo que usa el panel, y esa reutilización es
   la defensa entera.
3. **La separación de las dos puertas.** Una cookie del panel no debe abrir `/mcp`; un token Bearer
   no debe abrir `/api/`. Está probado en los dos sentidos, pero merece ojos de fuera.
4. **El manejo de secretos.** Tokens, API key cifrada en reposo, contraseñas con scrypt. Medido: la
   key no aparece en el fichero de base en ninguna de sus cuatro codificaciones.
5. **La exposición real.** El panel vive detrás de un túnel público. ¿Basta con contraseña?

**Lo que yo no le pediría:** cazar defectos antiguos de instalación. Esa parte está ejercitada en
producción —instalar, actualizar, migrar y verificar han corrido con evidencia medida— y es donde
más fácil es gastar tiempo sin encontrar nada.

## 9. Dónde está cada cosa

| Documento | Para qué |
|---|---|
| `docs/ARCHITECTURE.md` | Módulos y quién escribió cada uno |
| `docs/SECURITY.md` | Los 23 riesgos y su mitigación |
| `docs/PROJECT_MANAGEMENT.md` | Las 71 decisiones, con su porqué |
| `docs/ERROR_LOG.md` | Los 68 defectos **(estado obsoleto, ver §6.4)** |
| `docs/GUI-1.5.md` | El panel: diseño, criterios G01–G30 y evidencia |
| `docs/RUNBOOK.md` | Operación: instalar, actualizar, encender el panel, dónde vive cada valor |
| `docs/INSTALL-APPROVAL.md` | Cada instalación en producción, con su medición |
| `docs/PLAN-1.12.md` | Observabilidad: registro, métricas, exportación y diagnóstico, con lo que deliberadamente no hacen |
| `docs/UAT-CHECKLIST.md` | La aceptación A01–A18 **(sin rellenar)** |
