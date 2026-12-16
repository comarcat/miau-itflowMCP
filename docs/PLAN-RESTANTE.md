# Estado del roadmap hasta 2.0

Actualizado el **2026-12-16**. Producción ejecuta el paquete **1.10.0** con esquema
SQLite 12. Este paquete incluye las funciones de colaboración de 1.11 y operación
de 1.12. Esos números identifican hitos del roadmap.

## 1.10 — Credenciales seguras

Instalada y verificada en producción. Los permisos de metadatos se acotan por
identidad, cliente y credencial. El panel permite revisar y denegar solicitudes
locales auditadas. La aprobación queda bloqueada mientras no haya una fuente
fiable para verificar el cliente propietario. El uso de secretos permanece
desactivado. Evidencia: ITFlow MST-21, nota 150.

## 1.11 — Colaboración entre agentes

Dos sesiones MCP autenticadas compitieron por un mismo ticket sintético. Una
obtuvo la reclamación y la otra recibió un conflicto. Se verificaron traspaso y
liberación, con cero POST al ITFlow simulado. Las 36 pruebas dirigidas de
coordinación, panel y diagnóstico pasaron. Las reclamaciones viven en el MCP;
no cambian la asignación del ticket en ITFlow. Evidencia: MST-22, nota 152.

## 1.12 — Operación empresarial

Registro estructurado, métricas del panel, exportación de auditoría y diagnóstico
sin secretos están instalados. Se ensayó la restauración de un snapshot de
Proxmox en un clon LXC. Tras la restauración, se ajustó la escucha a loopback,
arrancó el servicio y se verificaron salud, aislamiento, integridad SQLite y
diagnóstico. La reconciliación tras un reinicio se probó con ITFlow simulado.
Se mantiene LXC nativo y Docker queda fuera del alcance. Evidencia: MST-23,
nota 151.

El propietario se encarga del cierre de MST-22 y MST-23 en la interfaz de ITFlow.
En el último intento automatizado ambos seguían abiertos y el conector rechazó
resolverlos por su precondición. Las notas 152 y 151 conservan la evidencia.

## 2.0 — Publicación comunitaria y diseño final

**Pendiente.** El propietario aplazó esta fase.

| Entregable | Qué hay hoy | Qué falta |
|---|---|---|
| Documentación para terceros | `docs/ESTADO-ACTUAL.md` se escribió justo para eso, y hay 30 documentos más | Falta el recorte: casi todo está escrito para el owner y para mí, no para un desconocido |
| Licencia y gobierno del repositorio | El repositorio es **privado** | Decisión del owner: si se publica, con qué licencia y qué queda fuera |
| Diseño final de la interfaz | El panel es funcional y feo a propósito | Trabajo de diseño real |
| Segunda barrera del panel | Movida a 2.0 por D-65, con Cloudflare Access como opción probable | Decisión y trabajo |
| Recuperación con segundo administrador | Pendiente desde el paso 7 de 1.7 | Decisión del owner: **quién es esa persona** |

**Lo que hay que mirar antes de publicar nada.** El repositorio contiene mediciones hechas contra la
instalación real del owner: rutas, nombres de host, identificadores de cliente y la estructura de su
ITFlow. Publicar exige una pasada de limpieza que hoy nadie ha hecho, y es un trabajo de revisión
línea a línea, no un `.gitignore`.
