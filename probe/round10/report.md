# Informe de validación · ronda 10

## Implementación

- C1: un fallo en la primera verificación real restaura los archivos y el enlace del par TLS previo, reinicia y comprueba la unidad, limpia el marcador y propaga el error antes de cualquier poda posterior a la confirmación.
- C2: `main()` toma la intención de actividad una vez y `upgrade()` conserva esa intención hasta el final; los mensajes de éxito identifican release y estado.
- La primera publicación TLS aprobada (`817af970`) no se modificó.

## Commits

- `94e8109` — Fix TLS rollback pruning and upgrade state sampling.
- `546febf` — Add round 10 live deployment validation (fixture corregido y harnesses C1/C2).
- Este informe se guarda en un commit separado.

## Cuatro checks y suite completa Linux

Se ejecutaron tres suites completas consecutivas dentro de `miau-itflow-test`, en Linux con Python 3.13.5. Las tres pasaron:

- Primera: `1086 passed in 151.15s (0:02:31)`.
- Segunda: `1086 passed in 150.56s (0:02:30)`.
- Tercera: `1086 passed in 151.12s (0:02:31)`.

Después pasaron los checks en Linux:

- `uv run ruff check .` — `All checks passed!`
- `uv run ruff format --check .` — `75 files already formatted`
- `uv run mypy` — `Success: no issues found in 23 source files`

La prueba dirigida de despliegue en Windows también pasó: `20 passed, 10 skipped`; los skips corresponden a requisitos POSIX que sí se ejecutaron en la distro Linux.

Antes de esas tres corridas hubo una suite de diagnóstico que terminó con 1084 pasadas y dos fallos del harness: la prueba nueva reutilizaba por error el nombre de una generación TLS preparada y el árbol transferido no incluía el runbook que lee otra prueba. Corregí ambos puntos, ejecuté la prueba C1 dirigida en Linux y luego hice las tres corridas consecutivas indicadas arriba.

## C1 · reversión TLS y reinicio real

En la prueba real, el primer probe HTTPS respondió correctamente. El harness hizo fallar solamente la primera verificación después de esa respuesta y dejó intactos las operaciones TLS/archivo, el reinicio y la verificación de recuperación. `configure-public-tls` terminó con código 1, propagando el fallo inyectado. La recuperación dejó el par previo en disco y volvió a enlazarlo; el contenido SHA-256 del certificado y de la clave restaurados coincidió con el contenido capturado antes de la operación. La ruta restaurada puede ser una copia preparada del mismo par TLS.

Después hice otro reinicio real de la unidad. La unidad quedó activa, `ss` atribuyó el listener al proceso de esa unidad, la huella SHA-256 del certificado servido coincidió con la generación enlazada y HTTPS devolvió `{"status":"ok"}` mediante resolución fijada al IP vigente.

La primera versión del harness comparaba la ruta física del symlink y rechazó la copia preparada del mismo par TLS aunque el comando ya había propagado el fallo. Corregí la comprobación para comparar el contenido del certificado y la clave, y repetí la prueba completa; el par coincidió y el reinicio posterior pasó.

## C2 · muestreo, transición forzada y veinte ciclos

En la transición forzada detuve la unidad inmediatamente después de la muestra inicial de estado. El upgrade conservó la intención inicial, la arrancó al activar la release, retornó 0 y dejó unidad y listener activos y verificados por HTTPS. El harness comprueba también que no apareció una segunda lectura que interpretara la unidad detenida como intención de dejarla apagada.

Completé veinte upgrades vivos seguidos de rollback. En los veinte, upgrade y rollback retornaron 0, el release enlazado volvió al previo, la unidad quedó activa, el listener del puerto 8765 perteneció al PID de la unidad y el certificado servido coincidió con el instalado; una sonda HTTPS verificada respondió correctamente tras cada operación. Cada mensaje de éxito del upgrade nombró el release y `servicio=activo`.

Los detalles reproducibles quedaron en `/root/r10/c2-cycles.json` dentro de la distro de pruebas.

Una primera invocación del harness C2 se detuvo después de activar correctamente la release porque la aserción comparaba el enlace absoluto de `current` con un nombre relativo. Volví a enlazar la release previa con rollback, confirmé unidad y HTTPS activos, corregí la aserción y repetí el conjunto completo de veinte ciclos; la repetición terminó correctamente.

## Interrupción nominal del listener

Durante un upgrade nominal medí HTTPS con una sonda TLS fijada al IP actual y un intervalo mediano observado de **100,0 ms**. Hubo 17 sondas fallidas; desde la última respuesta correcta antes de la interrupción hasta la primera respuesta correcta al recuperarse transcurrieron **1,80 s** (la primera sonda fallida a la primera correcta fueron 1,70 s). La medida es cercana a la referencia de ronda 9 de 1,94–1,96 s.

Los datos de muestra están en `/root/r10/c2-100ms-probes.json` dentro de la distro de pruebas.

## Secuencia TLS e idempotencia de `start`

Con el bundle verificado ejecuté la secuencia literal `install` → `configure-public-tls` → `start`; configuración TLS y arranque terminaron con código 0. A continuación ejecuté seis `start` consecutivos y, después de los ciclos de C2, otros cinco `start` consecutivos; todos terminaron con código 0. La unidad permaneció activa y HTTPS continuó respondiendo `{"status":"ok"}`.

## Entorno y límites

- Los 39 archivos del bundle dieron `OK` con `sha256sum --check SHA256SUMS` dentro de `miau-itflow-test`.
- Usé solo `miau-itflow-test`. No usé `miau-opus-verify`, `10.11.1.30`, DNS real, Cloudflare ni producción.
- El IP actual de `eth0` fue `172.20.3.3`. Antes de las comprobaciones live y durante los ciclos comparé `ss`, PID de systemd y huellas TLS locales/servidas; las peticiones HTTPS usaron resolución fijada.
- La instalación de laboratorio queda activa con TLS de prueba y release previa restaurada después de los ciclos.

## Propuesta de changelog

- Evitar podar la generación TLS restaurada al revertir y mantener una sola muestra de actividad durante upgrades.
