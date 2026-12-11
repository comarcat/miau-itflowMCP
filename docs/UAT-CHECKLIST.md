# Checklist de UAT para el owner

Versión para marcar mientras ejecuta. Los criterios de aceptación completos están en
[UAT.md](UAT.md); este documento no los cambia, los ordena para trabajar.

**Cómo usarlo.** Marque `[x]` solo cuando tenga la evidencia pegada en la línea de abajo.
Un caso sin evidencia no está aprobado, aunque haya funcionado. Si algo falla, marque
`[!]`, anote qué pasó y **no siga a la etapa siguiente** si la etapa tenía un gate.

**Regla que no cambia:** cualquier fallo en A02–A15, A17 o A18 bloquea producción. A16 se
valida solo con Claude Code y Codex (D-24).

---

## Etapa 1 — Simulación

Ya cubierta por la suite automática; usted no la ejecuta a mano. Solo registre la corrida.

- [ ] **Suite completa en verde** — A10, A11, A12, A13, A15 y A17 en simulación
  - Comando: `uv run pytest -q`
  - Resultado: `________ passed, ______ skipped` · Commit: `____________` · Fecha: `__________`

---

## Etapa 2 — Solo lectura en producción

Entrada: MCP instalado con `MCP_READ_ONLY=true`, allowlists revisadas, ITFlow 26.12.9.
**Ninguna mutación en esta etapa.** Si algo intenta escribir, deténgase.

- [ ] **A01 · Conexión y descubrimiento** — un cliente aprobado lista las herramientas y
  hace lecturas autorizadas; en la salida no aparece ningún secreto
  - Evidencia: `_________________________________________________`
- [ ] **A12 · Seguridad de lectura** — acceso cruzado a otro cliente o proyecto rechazado,
  y las herramientas prohibidas no están disponibles
  - Evidencia: `_________________________________________________`
- [ ] **LAN-1 · TLS válido** — con la raíz Origin confiada **solo en el proceso cliente**,
  `https://mcp-flow.miautrix.tech:8765/healthz` responde `{"status":"ok"}`
  - Evidencia: `_________________________________________________`
- [ ] **LAN-1b · La raíz no quedó global** — el mismo `curl` **sin** `--cacert` falla con
  código 60. Que falle es la prueba de que no amplió la confianza del equipo
  - Evidencia: `_________________________________________________`
- [ ] **LAN-2 · Sin token** — una solicitud a `/mcp` sin bearer devuelve **401**
  - Evidencia: `_________________________________________________`
- [ ] **LAN-3 · Origen no permitido** — desde una IP fuera de `MCP_ALLOWED_SOURCES`, con
  token válido, devuelve **403**
  - Evidencia: `_________________________________________________`
- [ ] **LAN-4 · Escucha acotada** — `sudo ss -lntp` muestra el puerto 8765 en la IP
  explícita; **no** en `0.0.0.0` ni `[::]`
  - Evidencia: `_________________________________________________`

---

## Etapa 3 — Respaldo de ITFlow · **Gate G5**

Nada de esta etapa lo hace el MCP. Es su respaldo y su autorización.

- [ ] Respaldo de ITFlow terminado — fecha, alcance y ubicación protegida
  - Evidencia: `_________________________________________________`
- [ ] Respaldo **verificado y restaurable** — no basta con que el archivo exista
  - Evidencia: `_________________________________________________`
- [ ] El respaldo de ITFlow es distinguible del respaldo SQLite del MCP
  - Evidencia: `_________________________________________________`
- [ ] Instalación de prueba y vuelta atrás del MCP aprobadas
  - Evidencia: `_________________________________________________`
- [ ] **G5 — autorizo escrituras únicamente en el proyecto piloto**
  - Firma y fecha: `_________________________________________________`

> **No continúe** si falta una fila. Sin G5, el MCP se queda en `MCP_READ_ONLY=true`.

---

## Etapa 4 — Escrituras en el proyecto piloto

Ventana autorizada, identidades limitadas al proyecto piloto, sin contactos. Verifique
cada escritura **leyéndola en la UI de ITFlow**, no en la respuesta del MCP.

- [ ] **A02 · Proyecto** — proyecto piloto visible en la UI, alcance y fechas correctos
  - ID en ITFlow: `__________` · Captura: `__________`
- [ ] **A03 · WBS y tareas** — dos tickets vinculados y tareas en orden, visibles
  - IDs: `__________` · Captura: `__________`
- [ ] **A04 · Actualización** — un campo permitido cambia y se verifica releyendo
  - Antes: `__________` → Después: `__________`
- [ ] **A05 · Nota y horas** — nota **interna**, duración correcta, **sin correo público**
  - Captura: `__________` · Verificación de correo: `__________`
- [ ] **A06 · Bloqueo** — causa y acción registradas, estado según el mapeo
  - ID: `__________` · Captura: `__________`
- [ ] **A07 · Gate** — pendiente impide completar; usted aprueba **en la UI** y entonces sí
  - Estado antes: `__________` → después: `__________`
- [ ] **A08 · Documento** — documento interno ligado al ticket; la versión previa se conserva
  - Captura e historial: `__________`
- [ ] **A16 · Clientes** — en **Claude Code** y **Codex**: una lectura, una escritura
  permitida por rol, y una escritura **prohibida** por rol que debe ser rechazada
  - Claude Code: `__________` · Codex: `__________`
  - Hermes: fuera de v0.1 por D-24, no se prueba
- [ ] **A18 · Privacidad** — tras A05 y A08, nada quedó público ni cruzado entre clientes
  - Evidencia: `_________________________________________________`

- [ ] **Cierre de la ventana** — `MCP_READ_ONLY=true` restaurado y servicio confirmado
  - Evidencia: `_________________________________________________`

> Un POST exitoso **no** es una aprobación humana ni un cierre.

---

## Etapa 5 — Progreso y cierre humano

- [ ] **A09 · Progreso** — coincide con la UI y distingue tareas de tickets
  - Evidencia: `_________________________________________________`
- [ ] **A14 · Cierre** — el trabajo pendiente bloquea la preparación; el cierre lo hace
  usted en la UI y se ve
  - Evidencia: `_________________________________________________`

---

## Gate G6 — decisión del owner

- [ ] **Acepto el UAT** · Fecha: `__________`
- [ ] **Autorizo producción** · Fecha: `__________`
- [ ] Casos fallidos pendientes de corrección: `_________________________________________`

> G6 no amplía alcances, no autoriza que el MCP apruebe gates, y no elimina la revisión
> humana del cierre.

---

## Registro de fallos

| Caso | Qué pasó | Fecha | Estado |
|---|---|---|---|
|  |  |  |  |
