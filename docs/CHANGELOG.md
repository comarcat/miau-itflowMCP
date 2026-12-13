# Registro de cambios — Miautrix ITFlow MCP

## 1.2.0 — 2026-12-12

- Añade listado, creación y actualización de credenciales, habilitados solo al configurar
  `ITFLOW_DECRYPT_PASSWORD` o `ITFLOW_DECRYPT_PASSWORD_FILE`; sin esa configuración, el servidor
  conserva su comportamiento anterior. Las contraseñas y semillas OTP se descartan en el servidor.
- Añade generación de contraseñas por el MCP y verificación de los metadatos legibles después de
  escribir.

Consulte [RELEASE-NOTES.md](RELEASE-NOTES.md) para los detalles operativos y límites.
