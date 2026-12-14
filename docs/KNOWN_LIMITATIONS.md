# Limitaciones conocidas — 1.7.0

Los huecos que son de la **API de ITFlow** y no de este servidor, con los pasos a mano que los suplen, estan en [MANUAL-STEPS.md](MANUAL-STEPS.md). El panel enseña la misma tabla en **API capabilities**, por identidad.

Lo que el sistema **no** puede hacer hoy. Separado en lo que es deliberado y lo que es deuda,
porque un revisor pierde el tiempo si no sabe cual es cual.

## Deliberadas: se decidieron asi y se defienden

| Limitacion | Razon |
|---|---|
| El panel **no crea administradores** | Es la accion con la que un panel comprometido se multiplica. Solo el instalador, por SSH (D-60) |
| El panel **no reinicia el servicio** | Exigiria privilegios que el usuario del servicio no tiene. En su lugar, recarga en caliente |
| El panel **no muestra nada de ITFlow** | Evita renderizar texto de clientes en una interfaz expuesta (D-41) |
| **No hay rollback por debajo de 1.5** | Una base migrada no la entiende una version anterior (D-36). **Entre versiones 1.5 en adelante si lo hay**: medido el 2026-12-13 con 1.6.1 instalada, `rollback --preview` prepara la vuelta a 1.5.0 sin restaurar la base |
| **No hay recuperacion de contrasena por correo** | Exigiria SMTP saliente; es decision aparte |
| **Un POST nunca se reintenta** | Reintentar duplica tickets y horas en un sistema de facturacion |
| El panel **no puede levantar los techos** del entorno | Solo puede estrechar, nunca abrir |
| **Un solo proceso por base de datos** | `flock` exclusivo. Impide un proceso MCP por agente, y obliga a detener el servicio para `admin-create` |

## Deuda: deberian dejar de ser ciertas

| Limitacion | Impacto | Estado |
|---|---|---|
| El alcance de credenciales es **por cliente y nada mas fino** | Una identidad de solo lectura ve los metadatos de todas las credenciales de su cliente | S-22 abierto. Hoy inerte porque la funcion no esta configurada |
| Detras del tunel, el bloqueo por direccion **no distingue atacantes**, y el panel expuesto tiene **una sola puerta** | El contador de 5 intentos es global en lugar de por origen; la auditoria registra el tunel | S-23 abierto. El bloqueo por usuario si funciona. La segunda barrera se movio a 2.0 por D-65, con Cloudflare Access como opcion probable |
| `admin-create` exige el **servicio detenido** | Ninguno hoy: el mensaje nombra la causa y da los tres comandos | ERR-062 cerrado en 1.6.1. El requisito sigue, por ser un proceso por base |
| El nombre de la identidad MCP **no llega a ITFlow** | Toda escritura aparece firmada por el usuario dueno de la API key. La atribucion por agente vive solo en la auditoria del MCP | Previsto: una API key de ITFlow por identidad, ya soportada en la base y sin cuentas creadas |
| Las **cinco identidades de produccion no caducan** | Sus tokens siguen siendo validos hasta que alguien los revoque o los rote a mano. La caducidad de 1.7 se aplica al alta, no hacia atras | Deliberado en la migracion 007 y consciente: caducar tokens vivos en un `ALTER TABLE` habria dejado fuera a los cinco agentes sin avisar. Para ponerles plazo basta **Rotate MCP token** con el plazo elegido, lo que entrega un token nuevo a cada agente |
| **Un solo administrador del panel** | Si el owner pierde el acceso no hay segunda persona, y no hay recuperacion por correo | Decision pendiente |
| Las pruebas en navegador real necesitan **Chromium**, que `uv sync` no descarga | Sin el, seis pruebas se omiten y RG16 queda con un hueco | Declarado, no escondido: la omision nombra `uv run playwright install chromium`. El arnes de DOM falso sigue, y ya se sabe que no basta: dejo pasar ERR-064 |
| Nadie ha ejercitado la **recuperacion desde snapshot** con reconciliacion | Si hay que volver atras, no sabemos si el procedimiento funciona | Movido a 2.0 por D-65, decision del owner. Es la brecha de riesgo mas grande que queda |
| La aceptacion A01-A18 esta **completa en simulacion y casi vacia en produccion** | 18 de 18 simuladas, **2 de 18 medidas contra el ITFlow real**; G5 se salto y G6 sigue sin firmar | Reconciliado en `docs/UAT-CHECKLIST.md` el 2026-12-13. Levantar la mitad de produccion exige ventanas del owner |

## Limites operativos medidos

| | |
|---|---|
| Interrupcion del oyente en un upgrade nominal | 1,80 s |
| Ciclos de upgrade y rollback con la unidad activa al final | 20 de 20 (medido cuando el rollback existia) |
| Retencion de resultados de operacion | 30 dias; la auditoria, 400 dias |
| Tamano maximo de peticion HTTP | 1 MiB |
| Certificado de origen | emitido hasta **2041**, que es demasiado y hay que reemitir |
