# Notas de versión — Miautrix ITFlow MCP 0.1.0.dev0

Fecha: 2026-12-12 · Commit: `b10adf3` · Licencia: AGPL-3.0-or-later

## Qué es

Un servidor MCP que da a Claude Code y Codex acceso auditado a ITFlow. Lee y, cuando se
habilita explícitamente, escribe a través de la API de ITFlow, dejando una fila de auditoría
por invocación. Nunca toca la base de datos de ITFlow: solo su API HTTP.

## Qué hace y qué no hace esta versión

Está en `PROJECT.md`, y conviene leerlo antes de instalar. Lo esencial:

- Arranca en **solo lectura**. Las escrituras requieren autorización del owner y scopes revisados.
- **No aprueba gates humanos** ni los habilita por MCP.
- **Hermes no es un cliente soportado** en v0.1 (D-24): su cliente valida contra el almacén de
  Windows y confiar ahí la raíz de Cloudflare haría que cualquier programa del equipo aceptara
  cualquier certificado emitido por Cloudflare, para cualquier nombre.
- Una operación de escritura **nunca se reintenta**: si no se puede confirmar, queda
  `outcome_unknown` y se informa, en vez de arriesgar un duplicado.

## Artefactos

| `miautrix_itflow_mcp-0.1.0.dev0-py3-none-any.whl` | `41acf909790e51d08b62a5755d7fd6a186af483a432816ba7abfa78fe4741185` |
| `miautrix_itflow_mcp-0.1.0.dev0.tar.gz` | `e77b9d6088fe1f7438233ab8b02493388a2fd9112f34ec2afb5c7847c3c4bc5d` |
| `miautrix-itflow-mcp-0.1.0.dev0-source.zip` | `1add061671539ac827716a8af6cab1d5bc7e292b5173f950c44e69023752800d` |

Verifique con `sha256sum -c SHA256SUMS` antes de instalar. El bundle de despliegue se arma
aparte con `deploy/assemble-release.sh`, que incluye su propio `SHA256SUMS` de 39 archivos y un
archivo `TARGET` con la versión de Python y la arquitectura previstas.

## Instalación

Siga `docs/RUNBOOK.md` en orden. Dos cosas que el runbook explica y que conviene no improvisar:

- **Fije `MCP_DB_PATH` antes de `install`.** Moverlo después deja la base sin preparar (ERR-037).
- **Ejecute `status` después de cada `upgrade`.** El resumen del comando describe el estado
  leído tras la sonda de salud, pero `status` es el que consulta el estado del momento.

El plan de pruebas de aceptación está en `docs/UAT-CHECKLIST.md`, ordenado para ejecutarlo y
marcarlo.

## Cómo se construyó esta versión

Cada grupo de trabajo pasó por un autor y por al menos una revisión independiente que repetía
las mediciones en vez de creerlas, en una distro desechable. El instalador necesitó doce rondas.
Los defectos encontrados y cerrados están en `docs/ERROR_LOG.md` con su evidencia, y las
decisiones de diseño en `docs/PROJECT_MANAGEMENT.md`.

Vale la pena saber qué clase de defectos aparecieron ahí, porque explica por qué se invirtió
tanto: un instalador privilegiado que administraba el árbol TLS dentro de un directorio
escribible por la cuenta del servicio (ERR-033); un `start` repetido que detenía un servicio
sano (ERR-034); una reversión que podaba la generación TLS que acababa de restaurar, con el
daño invisible hasta el siguiente reinicio (ERR-039); y un arnés de pruebas que aceptaba una
aserción fallida, es decir, un instrumento de medición roto (ronda 12).

## Pendiente conocido

- La instalación en el servidor del owner no se ha ejecutado: espera su autorización presencial.
- Las pruebas de aceptación A01–A18 las ejecuta el owner.
