# Limitaciones conocidas — 1.6.0

Lo que el sistema **no** puede hacer hoy. Separado en lo que es deliberado y lo que es deuda,
porque un revisor pierde el tiempo si no sabe cual es cual.

## Deliberadas: se decidieron asi y se defienden

| Limitacion | Razon |
|---|---|
| El panel **no crea administradores** | Es la accion con la que un panel comprometido se multiplica. Solo el instalador, por SSH (D-60) |
| El panel **no reinicia el servicio** | Exigiria privilegios que el usuario del servicio no tiene. En su lugar, recarga en caliente |
| El panel **no muestra nada de ITFlow** | Evita renderizar texto de clientes en una interfaz expuesta (D-41) |
| **No hay rollback** desde 1.5 | Una base migrada no la entiende una version anterior (D-36) |
| **No hay recuperacion de contrasena por correo** | Exigiria SMTP saliente; es decision aparte |
| **Un POST nunca se reintenta** | Reintentar duplica tickets y horas en un sistema de facturacion |
| El panel **no puede levantar los techos** del entorno | Solo puede estrechar, nunca abrir |
| **Un solo proceso por base de datos** | `flock` exclusivo. Impide un proceso MCP por agente, y obliga a detener el servicio para `admin-create` |

## Deuda: deberian dejar de ser ciertas

| Limitacion | Impacto | Estado |
|---|---|---|
| El alcance de credenciales es **por cliente y nada mas fino** | Una identidad de solo lectura ve los metadatos de todas las credenciales de su cliente | S-22 abierto. Hoy inerte porque la funcion no esta configurada |
| Detras del tunel, el bloqueo por direccion **no distingue atacantes** | El contador de 5 intentos es global en lugar de por origen; la auditoria registra el tunel | S-23. El bloqueo por usuario si funciona. Mitigacion: Cloudflare Access |
| `admin-create` exige el **servicio detenido** y su mensaje no lo dice | Unos minutos perdidos por quien no lea el runbook | ERR-062 abierto |
| El nombre de la identidad MCP **no llega a ITFlow** | Toda escritura aparece firmada por el usuario dueno de la API key. La atribucion por agente vive solo en la auditoria del MCP | Previsto: una API key de ITFlow por identidad, ya soportada en la base y sin cuentas creadas |
| **Un solo administrador del panel** | Si el owner pierde el acceso no hay segunda persona, y no hay recuperacion por correo | Decision pendiente |
| Las pruebas de interfaz corren contra un **DOM falso** y se omiten sin Node | Pueden pasar con la pagina real rota | Mitigado a mano: los 27 identificadores existen en `index.html` |
| El **estado del registro de defectos esta obsoleto** | Una docena de entradas dice «en correccion» para rondas que ya pasaron | Pendiente de un repaso entrada por entrada |
| La **aceptacion A01-A18 nunca se rellano** | El sistema funciona en produccion sin aceptacion escrita | `docs/UAT-CHECKLIST.md` casi vacio |

## Limites operativos medidos

| | |
|---|---|
| Interrupcion del oyente en un upgrade nominal | 1,80 s |
| Ciclos de upgrade y rollback con la unidad activa al final | 20 de 20 (medido cuando el rollback existia) |
| Retencion de resultados de operacion | 30 dias; la auditoria, 400 dias |
| Tamano maximo de peticion HTTP | 1 MiB |
| Certificado de origen | emitido hasta **2041**, que es demasiado y hay que reemitir |
