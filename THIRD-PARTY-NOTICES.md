# Avisos de terceros

El código propio de este repositorio está bajo AGPL-3.0; ver [LICENSE](LICENSE).
Este archivo lista el software de terceros del que depende y las atribuciones que su
licencia exige.

Las licencias de la tabla de dependencias se leyeron de los metadatos de los paquetes
instalados el 2026-12-11, no de memoria. El texto completo de cada licencia viaja dentro
de su paquete.

## Referencia consultada, sin código copiado

| Proyecto | Licencia | Uso |
|---|---|---|
| [asrrin29/itflow-mcp-server](https://github.com/asrrin29/itflow-mcp-server) (commit `45c9bb0`) | MIT · Copyright (c) 2026 asrrin29 | Auditado de lectura como referencia de diseño ([ADR-001](docs/ADR-001.md)). No se copió código. Se reutilizaron ideas: interpretar el campo `success`, comparar tokens en tiempo constante, rechazar configuración inválida al arrancar y simular HTTP con `httpx.MockTransport` |

Se acredita por transparencia, no por obligación: al no copiar código, la licencia MIT no
impone condiciones a este proyecto. Si alguna vez se copia código literal, su aviso de
copyright completo debe quedar en este archivo.

## Dependencias de ejecución

Cierre completo del lockfile (`uv export --no-dev`), no solo las directas.

| Paquete | Licencia |
|---|---|
| annotated-types | MIT |
| anyio | MIT |
| attrs | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| click | BSD-3-Clause |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| h11 | MIT |
| httpcore | BSD-3-Clause |
| httpcore2 | BSD-3-Clause |
| httpx | BSD-3-Clause |
| httpx2 | BSD-3-Clause |
| httpx2-jsfetch | BSD-3-Clause (solo se instala en Emscripten; no se usa en Linux ni Windows) |
| idna | BSD-3-Clause |
| jsonschema | MIT |
| jsonschema-specifications | MIT |
| mcp | MIT |
| mcp-types | MIT |
| opentelemetry-api | Apache-2.0 |
| pycparser | BSD-3-Clause |
| pydantic | MIT |
| pydantic-core | MIT |
| pyjwt | MIT |
| python-multipart | Apache-2.0 |
| pywin32 | PSF (solo en Windows) |
| referencing | MIT |
| rpds-py | MIT |
| sse-starlette | BSD-3-Clause |
| starlette | BSD-3-Clause |
| truststore | MIT |
| typing-extensions | PSF-2.0 |
| typing-inspection | MIT |
| uvicorn | BSD-3-Clause |

Dos notas que importan al distribuir:

- **certifi es MPL-2.0**, una licencia copyleft débil y por archivo. Obliga a publicar
  cambios *a los archivos de certifi*, y no se modifican. Usarlo como dependencia no
  impone nada al resto del proyecto.
- Ninguna otra dependencia es copyleft, así que ninguna añade condiciones a quien
  distribuya este servicio. La AGPL-3.0 de este repositorio es compatible con todas.

## Dependencias de desarrollo

Solo construyen y prueban; no se distribuyen con el servicio.

| Paquete | Licencia |
|---|---|
| pytest | MIT |
| anyio | MIT |
| ruff | MIT |
| mypy | MIT |
| trustme | MIT OR Apache-2.0 |
| hatchling (build backend) | MIT |

## Sistemas con los que se integra

ITFlow es software independiente al que este MCP accede por su API HTTP. No se incluye,
no se modifica y no se enlaza su código, así que su licencia no afecta a este repositorio.
