# Informe — ronda 8

## Resultado

Se implementaron A1–A6. La guardia de arranque valida que `current` y la unidad en disco correspondan a la misma release y que la base SQLite alcance el esquema requerido; ya no consulta marcadores de interrupción, PID, nonce ni `/run`, y conserva la salida 78. Los registros durables de interrupción siguen disponibles para recuperación y una rotación TLS interrumpida ya no bloquea el arranque.

`start` verifica la salud del servicio activo y devuelve éxito sin reiniciarlo. La recuperación TLS conserva `was_active` hasta verificar el listener, incluso ante un segundo fallo, y el retorno idempotente también verifica salud. Los errores de poda posteriores a la confirmación se registran sin revertir el estado confirmado. Las claves heredadas y las generaciones TLS se sobrescriben en el mismo inodo antes de desvincularlas; la inspección de claves legacy abre el directorio y archivo con `O_NOFOLLOW` y usa `fstat` sobre ese descriptor.

La instalación solo aplica migraciones preparatorias con el servicio detenido; las actualizaciones detienen y drenan el servicio antes de migrar. Esto evita abrir la SQLite que el listener activo está usando.

## Archivos y commits

- `deploy/mcp_deploy.py`
- `tests/deploy/test_mcp_deploy.py`
- `tests/deploy/live/run.sh`
- `tests/deploy/live/reboot-check.sh`
- Código y pruebas: `817af970ceff6b3a45df7d3efb4397f71b18a816` (`Fix startup guard and TLS recovery`)
- Informe: commit separado, posterior a este archivo.

## Validación automatizada

En `miau-itflow-test`, tres ejecuciones Linux consecutivas de la suite completa:

```text
uv run pytest -q -p no:cacheprovider
1080 passed in 152.69s (0:02:32)

uv run pytest -q -p no:cacheprovider
1080 passed in 149.60s (0:02:29)

uv run pytest -q -p no:cacheprovider
1080 passed in 149.60s (0:02:29)
```

Checks estáticos:

```text
uv run ruff check .
All checks passed!

uv run ruff format --check .
75 files already formatted

uv run mypy
Success: no issues found in 23 source files
```

## Validación de despliegue desechable

La matriz completa terminó con `Live systemd deployment and failure-recovery scenarios passed.` Incluyó la secuencia literal `install` → `configure-public-tls` → `start`; la salud HTTPS verificada devolvió `{"status":"ok"}` y `curl` sin `--cacert` falló como se esperaba. Cinco llamadas `start` consecutivas devolvieron 0, el servicio permaneció activo y la salud TLS se verificó.

El arranque con registro de rotación TLS interrumpida inició el listener y pasó la verificación. La vía idempotente de recuperación también terminó con el listener verificado. La unidad desparejada y la base por detrás del esquema dieron una denegación cada una, con `NRestarts=0`. La prueba de descriptor abierto verificó que las claves no conservaron los bytes originales después de la conversión. La matriz TLS, la restauración de actualizaciones fallidas y el error de limpieza de claves durante desinstalación también pasaron.

Se preparó una rotación interrumpida con un par TLS completo, se terminó y reinició la distro `miau-itflow-test`, y la verificación reescribió el mapeo del host en `/etc/hosts` usando la IP actual de `eth0`. Tras el reinicio, la unidad quedó activa con `NRestarts=0`, `/healthz` devolvió `{"status":"ok"}` y el registro durable siguió presente hasta limpiarlo. El fixture se desinstaló al terminar. No se usaron `miau-opus-verify`, `10.11.1.30`, DNS real, Cloudflare ni producción.

## Incidencias de verificación y trabajo pendiente

Durante las primeras ejecuciones, la consulta de salud inmediatamente tras el inicio systemd podía adelantarse al listener; se añadieron esperas acotadas en los scripts de integración y de reinicio. La matriz final pasó completa. No queda trabajo técnico pendiente conocido.

## Línea de changelog propuesta

`Reemplace la autorización de arranque por comprobaciones de release y esquema; haga idempotentes el arranque y la recuperación TLS, y sanee claves heredadas antes de eliminarlas.`
