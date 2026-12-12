# Informe de validación · ronda 12

## Cambios

- `upgrade` conserva su muestra inicial para fijar la intención. En la rama de la misma release, lee systemd de nuevo después de la sonda HTTPS; en ambas ramas de upgrade compara el estado final con la intención antes de anunciar y usa esa lectura en el mensaje de éxito. Una discrepancia produce código distinto de cero y no imprime un anuncio de éxito.
- Se añadió una prueba unitaria para el cambio activo → detenido durante la sonda.
- C1 ahora exige una confirmación escrita por Python después de todas las aserciones. El script también permite inyectar una `AssertionError` para comprobar que el shell rechaza esa ejecución aunque el desplegador haya devuelto el código esperado.
- `round11-replay-state.py` reenvía argumentos opcionales al ayudante SQLite; su ejecución real reveló que backup añade un quinto argumento.
- La prueba live nueva `round12-probe-state.py` cubre los dos cambios de estado después de la sonda y ERR-040.

## Commits

- `e0f23af` — `Verify upgrade state after health probe` (código y pruebas).
- El informe se guarda en un commit separado.

## Cuatro checks y tres suites Linux consecutivas

En `miau-itflow-test`, Python 3.13.5, con `PATH=/root/.local/bin:$PATH` y `UV_LINK_MODE=copy`:

| Comando | Resultado final |
|---|---|
| `uv sync` | Resolvió 47 paquetes e instaló 44. |
| `uv run pytest` (1) | `1088 passed in 148.57s (0:02:28)` |
| `uv run pytest` (2) | `1088 passed in 149.57s (0:02:29)` |
| `uv run pytest` (3) | `1088 passed in 152.07s (0:02:32)` |
| `uv run ruff check .` | `All checks passed!` |
| `uv run ruff format --check .` | `84 files already formatted` |
| `uv run mypy` | `Success: no issues found in 23 source files` |

Prueba focalizada adicional en Windows: `uv run pytest tests/deploy/test_mcp_deploy.py -q` → `20 passed, 12 skipped in 0.63s`. Los skips requieren rutas POSIX. El primer ensayo Linux de esta prueba unitaria falló porque el fake de salud no consumía la lectura adicional de estado; se corrigió el fake y las tres suites consecutivas posteriores pasaron.

## Transiciones y reintentos live

`tests/deploy/live/round12-probe-state.py` pasó en la distro permitida:

- Detuvo la unidad después de que la sonda HTTPS real respondió. `upgrade` devolvió error por la discrepancia y no anunció `servicio=activo`.
- Con intención detenida, arrancó la unidad justo antes de la lectura final. `upgrade` devolvió error y no anunció `servicio=detenido`.
- ERR-040: conservó la intención de la única muestra inicial activa y rechazó el servicio detenido después.

`round11-replay-state.py` completó ambas transiciones inversas y veinte reintentos con el mismo bundle. Cada reintento devolvió 0, anunció `servicio=activo`, dejó al PID de systemd como propietario de 8765 y comprobó HTTPS y el certificado servido.

`round10-c2-cycles.py` completó 20/20 upgrades con rollback. Todos devolvieron 0 y terminaron con la unidad activa, el listener del proceso systemd, huellas SHA-256 instalada/servida coincidentes y HTTPS sano. La transición adicional de ERR-040 también pasó. La medición nominal registró 88 sondas de 100 ms, intervalo mediano de `0.100000371 s` y 18 fallos durante el corte esperado.

## C1 · rollback y fallo del arnés

`round10-c1-rollback.sh` pasó con el despliegue real de la distro de prueba. La falla de verificación se inyectó después de una sonda sana; el arnés confirmó el par TLS anterior y sus hashes, luego reinició systemd y obtuvo HTTPS sano.

Después se ejecutó con `R12_INJECT_ASSERTION_FAILURE=1`. La aserción deliberadamente fallida impidió escribir la confirmación final y el shell devolvió distinto de cero con `The Python verification assertions did not all complete successfully.` Se reinició después la unidad de prueba y se verificó su listener y HTTPS.

## Secuencia de instalación y controles de arranque

En `miau-itflow-test` ejecuté literalmente `install` → `configure-public-tls` → `start`, seguido por cinco `start`. Las operaciones terminaron con código 0. También comprobé que una rotación TLS interrumpida permite arrancar y que tanto una unidad desparejada como un esquema atrasado se niegan con `NRestarts=0`; restauré la unidad y el esquema después de cada inyección.

Estado final: `ss -ltnp` atribuyó el listener `172.20.3.3:8765` al PID 237 de `miautrix-itflow`; la huella SHA-256 servida coincidió con la instalada (`4F:9C:…:83:23`), y `curl --cacert ... --resolve mcp-flow.miautrix.tech:8765:172.20.3.3 https://mcp-flow.miautrix.tech:8765/healthz` respondió `{"status":"ok"}`.

La publicación TLS de la ronda 8 no se modificó. La secuencia, cinco arranques, recuperación de rotación y guardas de unidad/esquema se volvieron a comprobar en esta ronda.

## Límites y fallos durante la validación

- Todo el trabajo live se limitó a `miau-itflow-test`; no instalé en `10.11.1.30` ni contacté DNS real, Cloudflare, ITFlow o producción.
- Una primera ejecución de `round11-replay-state.py` encontró que su wrapper SQLite no aceptaba el argumento de backup; se amplió para reenviarlo. Otra se ejecutó antes de que el bundle estuviera convergido y no observó la transición prevista. Después de converger, se repitió el arnés completo y pasó, incluidos los 20 reintentos.
- Un `ruff format --check .` intermedio encontró el nuevo helper sin formatear. Se formateó y los checks finales pasaron.
- La instalación de prueba quedó activa y sana al terminar.

## Propuesta de changelog

- Releer el estado del servicio después de la sonda de salud antes de anunciar un upgrade, y exigir que C1 confirme sus aserciones antes de aceptar la prueba.
