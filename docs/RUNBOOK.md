# Runbook de instalación y operación

## Alcance y estado de validación

El servicio se instala en el mismo LXC Debian 13 que aloja ITFlow, pero usa un usuario del sistema independiente (`miautrix-itflow-mcp`), no pertenece a `www-data` y no debe poder leer la aplicación, `config.php` ni el socket MariaDB. El paquete solo consume la API HTTP(S). La instalación nunca habilita escrituras: `MCP_READ_ONLY=true` es obligatorio hasta autorización posterior. **No se ha probado el kit en un servidor real ni se ha probado ninguna escritura real.** Las rutas, permisos efectivos, conexión TLS, consumo y sandbox systemd deben verificarse por el owner en ventana controlada.

## Instalar y configurar

1. Copie el release verificado al host sin incluir secretos; revise checksum y procedencia.
2. Como root ejecute `bash deploy/install.sh --dry-run` para revisar acciones y luego `bash deploy/install.sh`. El script no se ha ejecutado como parte de esta tarea.
3. Edite `/etc/miautrix-itflow-mcp/server.env` con `root`, manteniendo `0640`, y cargue la API key en `/etc/miautrix-itflow-mcp/itflow-api-key` con `root:miautrix-itflow-mcp`, modo `0640`. No ponga secretos en comandos, historial, unit o logs.
4. Cree `identities.toml` con hashes SHA-256 de tokens aleatorios de 32 bytes y scopes mínimos; configúrelo en el env con modo `0640`. Guarde tokens originales fuera del servidor MCP y entréguelos por canal seguro.
5. Mantenga `MCP_READ_ONLY=true`, `MCP_BIND=127.0.0.1` y clientes/proyectos limitados. No active el servicio antes de revisar la configuración.

La cuenta debe quedar fuera de `www-data`; valide con `id miautrix-itflow-mcp`, `namei -l` sobre la ruta ITFlow y `sudo -u miautrix-itflow-mcp test ! -r /RUTA/ITFLOW/config.php`. Confirme que no puede abrir el socket MariaDB. Si el LXC no soporta `IPAddressDeny/Allow` o alguna opción de aislamiento, `systemd-analyze verify` y `journalctl -u` mostrarán el fallo; quite solo las directivas no soportadas y mantenga el bind loopback, usuario dedicado y protecciones restantes. No habilite escritura como solución.

## Verificar y conectar clientes

Ejecute `systemctl enable --now miautrix-itflow-mcp`, compruebe `systemctl status`, `curl http://127.0.0.1:8765/healthz` y que el socket no escucha en una interfaz pública (`ss -lntp`). El proxy TLS, si se añade, debe autenticar cliente y pasar solo a loopback. Conecte los clientes MCP a `/mcp` por el mecanismo de autenticación soportado y entregue a cada cliente un token distinto; no reutilice identidad ni confíe en headers arbitrarios. Empiece con lectura y compruebe cada identidad.

Si el nombre público de ITFlow resuelve a Cloudflare desde el propio host, use un nombre DNS privado que apunte directamente a la IP de origen o una entrada DNS de resolución local para ese nombre y conecte al origen. Mantenga `https://` con el nombre que aparece en el certificado, validación TLS habilitada y CA de origen configurada en `ITFLOW_CA_FILE` si procede. Nunca desactive la verificación TLS ni use `-k`.

## Logs, rotación y respaldo

Use `journalctl -u miautrix-itflow-mcp -f` y `journalctl -u miautrix-itflow-mcp --since today`. Logs no deben contener bodies, tokens o API key. Para rotar la API key, cree una nueva en ITFlow, actualice el archivo protegido y reinicie; revoque la anterior tras confirmar lecturas. Para rotar tokens, genere nuevos tokens aleatorios, actualice sus hashes en `identities.toml`, distribuya los nuevos de forma segura, reinicie y revoque los anteriores.

Detenga temporalmente el servicio y use SQLite `.backup` (no una copia simple de un archivo abierto) para `/var/lib/miautrix-itflow-mcp/state.sqlite3`; restrinja el backup a root y cifre el destino fuera del LXC. Para restaurar, detenga el servicio, valide el backup con `sqlite3 BACKUP 'PRAGMA integrity_check;'`, restaure dueño/modo y arranque. Un backup local en el mismo LXC no protege ante pérdida del host.

## Actualizar y volver atrás

Revise release, checksum y compatibilidad; `bash deploy/upgrade.sh --dry-run` presenta la secuencia. La actualización crea una release aislada, respalda SQLite con `.backup`, cambia `current` y reinicia. Si no arranca, el script vuelve al destino anterior cuando falla el arranque. Para rollback manual, identifique el release anterior con `readlink -f /opt/miautrix-itflow-mcp/current` antes de actualizar y ejecute `bash deploy/rollback.sh ID_RELEASE`. No restaure SQLite a ciegas: una DB escrita por una versión nueva puede no ser compatible con la anterior; primero concilie operaciones y use un backup consistente.

## Operación `unknown`

No repita un POST con resultado `unknown`. Revise la operación y su referencia en auditoría y consulte ITFlow en la UI/API de solo lectura para determinar si el cambio se aplicó. Si se encuentra, marque/recupere mediante el mecanismo soportado por la aplicación; si no se puede demostrar, deje la operación para revisión humana y no reutilice el identificador con otro payload. Registre evidencia redactada y decisión del owner. La ausencia temporal en una lectura no demuestra que el POST no se aplicó.
