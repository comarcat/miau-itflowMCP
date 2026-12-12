# Round 7 · frontera del árbol TLS y recuperación de rotación

## Cambios

- Moví el árbol TLS a `/etc/miautrix-itflow-mcp/tls`; el padre y los directorios de generación quedan `root:miautrix-itflow-mcp 0750`.
- La cadena queda `root:miautrix-itflow-mcp 0640`; la clave mantiene `miautrix-itflow-mcp:miautrix-itflow-mcp 0600`, según la corrección del coordinador.
- Actualicé `TLS_KEY`, `MCP_TLS_CHAIN_FILE`, `MCP_TLS_KEY_FILE`, el inventario `status`, `uninstall` y la limpieza con sobrescritura de restos del layout anterior.
- La recuperación conserva la generación previa hasta limpiar el registro. El guard devuelve 78 ante una operación interrumpida y la unidad declara `RestartPreventExitStatus=78`; el acuse de autorización evita la carrera entre `systemctl start` y el guard.
- Añadí cobertura unitaria del layout y el guard, y amplié el harness live con H7, las interrupciones TLS, H4 y las pruebas de permisos.

Archivos modificados: `deploy/mcp_deploy.py`, `deploy/assemble-release.sh`, `tests/deploy/test_mcp_deploy.py`, `tests/deploy/live/run.sh`. También se creó este informe.

## Verificación

- `uv run pytest -q -p no:cacheprovider`: tres corridas Linux consecutivas, todas limpias:
  - `1073 passed in 152.65s (0:02:32)`
  - `1073 passed in 150.22s (0:02:30)`
  - `1073 passed in 150.69s (0:02:30)`
- `uv run ruff check .` → `All checks passed!`
- `uv run ruff format --check .` → `77 files already formatted`
- `uv run mypy` → `Success: no issues found in 23 source files`
- `uv run pytest -q -p no:cacheprovider tests/deploy/test_mcp_deploy.py` → `14 passed, 3 skipped in 0.50s` (los skips son verificaciones de rutas/shebang POSIX en Windows).
- `git diff --check` → sin errores.

El harness live completo terminó con `Live systemd deployment and failure-recovery scenarios passed.` Incluyó los reintentos TLS interrumpidos, verificación de `/healthz` al final, limpieza de la generación previa, H4 y las mediciones H1.

## H7 · secuencia literal

Ejecutada en Debian 13 desechable `miau-itflow-test`, con CA y certificados desechables, antes del primer `start`:

```text
H7 configure-public-tls: exit=0
H7 start: exit=0
H7 trusted HTTPS response: {"status":"ok"}
H7 curl without --cacert: failed as expected
PASS H7 clean install, TLS before first start, trusted local health and unchanged system trust
```

No se instaló nada en `10.11.1.30` ni se contactó DNS real, Cloudflare o producción.

## Frontera de permisos observada

Salida de `stat` en la distro desechable:

```text
755:root:root /etc
750:root:miautrix-itflow-mcp /etc/miautrix-itflow-mcp
750:root:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/tls
750:root:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/tls/gen-18f06774356f9df4
640:root:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/tls/current/fullchain.pem
600:miautrix-itflow-mcp:miautrix-itflow-mcp /etc/miautrix-itflow-mcp/tls/current/server-key.pem
```

Como cuenta del servicio: `ETC=denied /etc=denied tls-rename=denied key-unlink=denied key-replacement=denied`.

H4 produjo `ActiveState=failed NRestarts=0 Result=exit-code` y una sola negativa del guard en el journal. El servicio arrancó tras limpiar el marcador.

## Pendiente

No queda trabajo de implementación pendiente. No edité `docs/RUNBOOK.md`, `docs/PROJECT_MANAGEMENT.md`, `docs/TASKS.md`, `docs/CHANGELOG.md` ni módulos de contrato/seguridad.

Propuesta de changelog: «Desplaza TLS bajo `/etc`, limpia restos del layout anterior y recupera rotaciones interrumpidas sin consumir reintentos de systemd».
