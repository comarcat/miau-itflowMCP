# Informe de validación · ronda 11

## Cambios

- En el reintento con la misma release, el estado inicial sigue decidiendo la intención del upgrade. Antes de anunciar el resultado se vuelve a leer el estado real: si no coincide con esa intención, `upgrade` devuelve 1 con un error explícito; si coincide, anuncia el estado real y comprueba salud cuando está activo.
- El arnés C1 exige el código 1 esperado y el mensaje de la falla inyectada después del probe HTTPS real. Sigue comprobando las dos sondas, el enlace al par anterior, ambos archivos y sus hashes, y un reinicio real de systemd con HTTPS sano.
- Se añadió `round11-replay-state.py` para reproducir las dos transiciones entre la comprobación de esquema y el retorno y validar veinte reintentos con el mismo bundle.

## Commits

- `86c878c` — Report actual service state on repeated upgrades (código y pruebas).
- Este informe se guarda en un commit aparte.

## Cuatro checks y tres suites Linux consecutivas

En `miau-itflow-test`, Python 3.13.5, después de `uv sync` (47 paquetes resueltos y 44 instalados):

| Comando | Resultado |
|---|---|
| `uv run pytest` (1) | `1087 passed in 147.68s (0:02:27)` |
| `uv run pytest` (2) | `1087 passed in 149.40s (0:02:29)` |
| `uv run pytest` (3) | `1087 passed in 150.53s (0:02:30)` |
| `uv run ruff check .` | `All checks passed!` |
| `uv run ruff format --check .` | `82 files already formatted` |
| `uv run mypy` | `Success: no issues found in 23 source files` |

La prueba dirigida en Linux terminó con `31 passed in 0.38s`. En Windows, `uv run pytest tests/deploy/test_mcp_deploy.py -q` terminó con `20 passed, 11 skipped`; los skips son las comprobaciones POSIX que se ejecutaron en Linux.

## ERR-041 y transición C2

Con la release ya convergida, el arnés detuvo la unidad después de la comprobación del esquema y la inició antes del retorno. `upgrade` devolvió 1 por discrepancia entre la intención inicial (detenido) y el estado real (activo); no imprimió un anuncio de éxito ni `servicio=detenido`. La unidad conservó el listener y el certificado TLS esperado, comprobados por PID, SHA-256 y HTTPS 200.

La transición C2 inversa empezó activa y detuvo la unidad después de la comprobación de esquema. `upgrade` devolvió 1 por la discrepancia, y el servicio estaba detenido al verificarlo. Luego lo arranqué y verifiqué de nuevo.

Después de las dos transiciones repetí veinte veces el mismo bundle convergido. En las veinte, el proceso devolvió 0, anunció `servicio=activo`, dejó la unidad activa y mantuvo el puerto 8765 en manos del PID de systemd. En cada vuelta la huella SHA-256 servida coincidió con el certificado instalado y HTTPS respondió 200.

## C1 · recuperación TLS

`round10-c1-rollback.sh` pasó en `miau-itflow-test`. La configuración falló con código 1 y reportó el mensaje inyectado, después del primer probe HTTPS sano. El arnés observó dos probes reales, confirmó que el enlace apuntaba al par anterior restaurado y que certificado y clave estaban presentes y tenían sus hashes previos. Después ejecutó `systemctl restart`; systemd dejó la unidad activa, su PID fue dueño del listener, la huella SHA-256 del certificado servido coincidió con la instalada y HTTPS devolvió `{"status":"ok"}`.

## Veinte ciclos y sondas de 100 ms

`round10-c2-cycles.py` completó 20/20 upgrades y rollbacks. Cada operación devolvió 0; después de cada rollback, la release previa volvió a quedar enlazada y la unidad quedó activa, con listener, certificado y HTTPS verificados. La transición forzada de activo a detenido inmediatamente después de la muestra inicial también pasó: el upgrade conservó la intención y dejó el servicio activo.

Durante un upgrade nominal se registraron 85 sondas HTTPS. El intervalo mediano fue `99.9999 ms`; hubo 17 fallos consecutivos. Entre la última sonda correcta previa y la primera correcta posterior transcurrieron `1.8000 s`, frente a la referencia de `1.80 s`. Del primer probe fallido al siguiente correcto transcurrieron `1.6999 s`. Los datos están en `/root/r10/c2-100ms-probes.json` dentro de la distro.

## Secuencia de instalación y arranque

Ejecuté en este orden `install` → `configure-public-tls` → `start` y cinco invocaciones adicionales de `start`. Todas devolvieron 0; la configuración TLS informó que ya estaba convergida. La unidad terminó activa, el PID 236 era dueño del listener en `172.20.3.3:8765` y una petición HTTPS con `curl --resolve` y la CA de laboratorio devolvió `{"status":"ok"}`.

Los escenarios de arranque con rotación TLS interrumpida y de rechazo por unidad desparejada o esquema atrasado pasaron en la validación Linux de ronda 10, documentada en `probe/round10/report.md`. No se volvieron a ejecutar en esta ronda; D1 sólo modifica el reintento de upgrade con release coincidente y D2 sólo cambia el arnés C1.

## Límites del entorno

- Usé solo `miau-itflow-test`. No instalé en `10.11.1.30` ni contacté DNS real, Cloudflare o producción.
- Antes de las operaciones live verifiqué que `ss -ltnp` atribuía 8765 al proceso de la unidad y que el certificado servido coincidía con el instalado. Las sondas HTTPS usaron IP fijada y la CA del laboratorio.
- La instalación de prueba quedó activa y saludable al terminar.

## Propuesta de changelog

- Verificar el estado real del servicio antes de anunciar el resultado de un upgrade repetido.
