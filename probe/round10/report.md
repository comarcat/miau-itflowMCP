# Informe de implementación · ronda 10

## Cambios

- C1: ante un fallo de verificación de `configure-public-tls`, se restaura el enlace y la configuración previos, se reinicia y verifica la unidad y se propaga el error inicial antes de llegar a la limpieza de confirmación. Añadí una prueba para la primera verificación fallida y la ausencia de poda.
- C2: `main()` toma la intención de actividad una sola vez y la pasa a `upgrade()`; la instalación auxiliar del upgrade reutiliza esa muestra. El upgrade ya no vuelve a consultar el estado para decidir si para la unidad. Su mensaje de éxito nombra la release y el estado previsto, e incluye verificación de salud para una release idéntica que debía estar activa.
- La primera publicación TLS aprobada (`817af970`) no se modificó.

## Archivos y commits

- `deploy/mcp_deploy.py`
- `tests/deploy/test_mcp_deploy.py`
- Commit de código y pruebas: `94e8109` (`Fix TLS rollback pruning and upgrade state sampling`).
- Informe: `probe/round10/report.md` (commit separado pendiente).

## Comprobaciones ejecutadas

- `uv run pytest tests/deploy/test_mcp_deploy.py -q`: **20 passed, 10 skipped** (Windows; las pruebas POSIX quedan omitidas).
- `uv run ruff check .`: **All checks passed!**
- `uv run ruff format --check .`: **79 files already formatted**.
- `uv run mypy`: **Success: no issues found in 23 source files**.
- Corrida completa de `uv run pytest -q` tras el commit de código: **1071 passed, 15 skipped in 181.63s** (Windows). La salida final confirmó estos quince skips por diferencias de plataforma POSIX/Windows.

## Validación de despliegue pendiente

La distro `miau-itflow-test` existe, y se comprobó que la unidad estaba activa y escuchaba en el puerto configurado. Su `/mnt/d` no está montado, por lo que no pude entregar el bundle del workspace a esa distro. No desplegué, instalé ni modifiqué nada allí. Por eso no se ejecutaron la regresión C1 con reinicio real, la secuencia literal `install` → `configure-public-tls` → `start`, los cinco `start`, los veinte ciclos vivos de upgrade/rollback, la transición forzada entre muestras ni la medición de interrupción con sondas de 100 ms. No hay medida nueva de interrupción; la referencia de ronda 9 (1,94–1,96 s) permanece como única medición disponible.

Tampoco se completó el criterio de tres corridas Linux consecutivas: la única suite completa lanzada en esta sesión se ejecutó en Windows. La prueba POSIX de C1 fue omitida en Windows.

## Propuesta de changelog

- Corregir la reversión TLS para evitar podar la generación restaurada y conservar una única muestra de actividad durante upgrades.

