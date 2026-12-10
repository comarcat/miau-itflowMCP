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
| ERR-004 | 2026-12-10 | 1.2 | Alta | Una operación `unknown` podía volver a enviarse y duplicar datos | En corrección |
| ERR-005 | 2026-12-10 | 1.3 | Alta | Al detener el servicio se cortaba sin cerrar la base de datos ni las operaciones en curso | En corrección |
| ERR-006 | 2026-12-10 | 1.3 | Media | Un token puesto en la URL quedaba en el registro de accesos | En corrección |
| ERR-007 | 2026-12-10 | 1.4 | Alta | El simulador aceptaba peticiones que ITFlow rechaza, y ocultaba errores del MCP | En corrección |
| ERR-008 | 2026-12-10 | 1.4b | Alta | El servicio instalado no podía leer su clave y el rollback automático no funcionaba | En corrección |

Todos se detectaron en revisión, antes de integrar en `main`. Ninguno llegó a producción.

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
