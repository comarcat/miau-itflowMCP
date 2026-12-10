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
| — | — | — | — | Sin errores registrados | — |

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
