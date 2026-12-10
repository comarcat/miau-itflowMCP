# Pruebas de aceptación UAT

Este plan no registra casos como aprobados. La validación real seguirá D-08: **simulación**, **solo lectura en producción**, **backup** y, únicamente con autorización expresa del owner, **escrituras limitadas al proyecto piloto**. A11 (timeout) y los casos de 5xx de A13 solo se demuestran en el fake; no se inducirán fallos en producción.

Evidencia sugerida por caso: salida de prueba, logs redactados, versión ITFlow, identificadores, capturas de la UI y commit. No adjuntar keys, tokens, datos de otros clientes ni respuestas completas con información sensible.

| ID | Fase | Precondiciones | Pasos | Resultado esperado | Evidencia a adjuntar | Resultado |
|---|---|---|---|---|---|---|
| A01 | Solo lectura | MCP configurado con key y token de prueba del owner | Consultar health y listar herramientas; ejecutar lectura autorizada | Descubrimiento y lectura funcionan; ningún secreto en salida | Salida redactada, versión y log | |
| A02 | Escritura piloto | A01 aprobado; proyecto piloto interno aprobado por owner | Crear proyecto interno y revisar en UI | Cliente 0 y fechas correctas; referencia conservada | ID, captura UI, auditoría | |
| A03 | Escritura piloto | Proyecto piloto disponible | Crear dos tickets vinculados y tareas | Relación y orden visibles en UI | IDs y capturas | |
| A04 | Escritura piloto | Entidad del piloto y marca actual conocida | Actualizar campo permitido y releer | Cambio coincide con ITFlow; conflicto concurrente informado | Valores antes/después | |
| A05 | Escritura piloto | Ticket interno sin contacto | Añadir nota interna y registrar duración | Nota Internal y tiempo correcto; sin correo público | Captura y auditoría redactada | |
| A06 | Escritura piloto | Ticket piloto sin contacto; mapeo revisado | Reportar bloqueo | Causa y siguiente acción quedan registradas; estado solo cambia si está configurado | ID y captura | |
| A07 | Escritura piloto + UI humana | Tarea con gate y aprobador owner | Solicitar gate; intentar completar; owner aprueba en UI y volver a comprobar | Gate pendiente impide completar; aprobación humana permite completar | Estados UI y salida | |
| A08 | Escritura piloto | Proyecto interno y documento de prueba | Crear y actualizar documento | No visible al cliente; versión previa preservada; referencia interna | Captura UI e historial | |
| A09 | Solo lectura | Tickets y tareas del piloto existentes | Consultar estado de proyecto | Estadísticas distinguen tareas y tickets y coinciden con UI | Salida y captura | |
| A10 | Simulación | Fake y almacenamiento local de prueba | Repetir mismo operation_id; luego cambiar payload | No duplica; payload distinto devuelve mismatch | Salida de pruebas | |
| A11 | Simulación (solo fake) | Fake con timeout antes/después del POST | Ejecutar una operación y simular ambos tiempos | POST no se repite; posible aplicación queda unknown y se concilia | Prueba y auditoría fake | |
| A12 | Simulación y solo lectura | Dos identidades con scopes separados | Intentar acceso cruzado y revisar rutas permitidas | Acceso fuera de alcance equivale a not_found; rutas prohibidas no existen | Pruebas y lista de endpoints | |
| A13 | Simulación; 5xx solo fake | Fake configurado con respuestas adversas | Probar success False HTTP 200, 403, 429, timeout, 5xx, JSON inválido y datos inválidos | Errores clasificados sin filtrar cuerpo upstream ni secretos | Resultados de fake | |
| A14 | Simulación y lectura piloto | Proyecto con trabajo pendiente | Preparar cierre; luego confirmar cierre humano en UI si autorizado | Impedimentos detectados; MCP no cierra proyecto | Lista de bloqueos y captura | |
| A15 | Simulación y despliegue | SQLite de prueba respaldado | Reiniciar servicio y recuperar estado | Auditoría persiste y operaciones pendientes requieren conciliación | Logs y estado SQLite | |
| A16 | Simulación y lectura piloto | Clientes MCP instalados; permisos por rol definidos | Conectar Claude, Codex y Hermes; Windmill solo si hay cliente compatible | Cada cliente opera con su identidad y rol; escritura solo tras autorización | Config redactada y salidas | |
| A17 | Simulación | Fake, dos llamadas concurrentes con mismo ID | Lanzar las dos llamadas | Una reserva evita POST duplicado; otra llamada queda en progreso o reutiliza resultado | Prueba de concurrencia | |
| A18 | Simulación y escritura piloto | Sin contactos en entidades piloto | Verificar notas, documentos, alcance y eventos de notificación | Sin divulgación pública ni cruce de datos; eventos potenciales conocidos | Eventos del fake, capturas y auditoría | |
