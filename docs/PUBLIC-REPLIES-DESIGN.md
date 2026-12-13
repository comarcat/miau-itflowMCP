# Respuestas públicas a clientes — diseño

Estado: **decidido, programado como 1.4, sin implementar**. Fecha: 2026-12-12. Autor: arquitecto.

Petición del owner: «debemos en el GUI añadir que las notas sean públicas o internas, no solo
manejar internas». Decisiones del owner el 2026-12-12: el agente envía **de forma autónoma**, sin
liberación humana; puede **leer** las respuestas públicas con una bandera explícita; y esto va
**después** de 1.2 y 1.3 de credenciales.

---

## 1. Lo que hay hoy, medido

Medido en `flow.miautrix.tech` (10.11.1.30) y en este repositorio el 2026-12-12.

| Hecho | Dónde |
|---|---|
| `ticket_reply_type` es `Internal` por defecto o `Public`, y **`Public` envía correo al contacto y a todas las personas en copia** | `api/v1/ticket_replies/create.php:15-16` |
| El envío lo hace `ticketMailReply(...)`, el mismo camino que la respuesta de un agente desde la interfaz | `create.php:147-152` |
| Una respuesta pública también fija `ticket_first_response_at` si estaba vacío, así que **mueve métricas de SLA** | `create.php:90` |
| El SMTP está configurado y operativo: `mail.miautrix.tech:587`, remitente `flow@miautrix.tech`, nombre «Miautrix.Tech» | tabla `settings` |
| ITFlow audita el tipo de respuesta y nombra la API key | `create.php:137-138` |
| El MCP fuerza `"Internal"` en nueve sitios | `tools/tickets.py`, `tools/tasks.py` |
| `get_ticket` **descarta** toda respuesta que no sea interna | `tools/tickets.py:443` |
| Unas treinta pruebas afirman que ninguna llamada contacta a un cliente | `assert_no_customer_contact` |

**Esto no es un cambio de interfaz.** El panel es donde vivirá el interruptor; la capacidad son
herramientas del MCP, su rol, su auditoría y sus límites.

---

## 2. Qué se está cambiando, dicho sin adornos

Esta función **retira S-07** de [SECURITY.md](SECURITY.md) —«Correo o SMS a un cliente → notas
`Internal`, sin `ticket_notify`, estados en allowlist y solo en tickets internos sin contacto ni
personas en copia»— y **materializa a propósito R-12** de
[PROJECT_MANAGEMENT.md](PROJECT_MANAGEMENT.md), el riesgo que se dejó abierto: «La API contacta a
clientes por SMS o correo».

Tres consecuencias que no son evidentes y que quedan escritas para que nadie las descubra tarde:

**Es la primera escritura irreversible del MCP, y la primera que sale hacia un tercero.** Un ticket
se edita, una tarea se reabre, una operación con resultado desconocido se reconcilia. Un correo
enviado no se desenvía. ITFlow puede archivar la respuesta; el correo ya salió, en nombre de la
empresa del owner.

**Abre una puerta de inyección de instrucciones.** Para redactar algo sensato el agente tiene que
leer lo que escribió el cliente, y ese texto entra en el contexto del modelo. El diseño de este MCP
ya trata el texto de ITFlow como dato no confiable por esa razón (S-08). La diferencia es que hasta
ahora una inyección lograda podía, como máximo, escribir una nota interna o mover un ticket. A
partir de 1.4 puede **provocar un correo a un cliente**.

**El owner eligió envío autónomo sabiendo esto.** El arquitecto recomendó liberación humana por
respuesta y el owner decidió lo contrario, para que el agente pueda reemplazarlo cuando está lejos,
que es el objetivo de todo esto. Queda registrado como D-56. La recomendación no se repite en cada
documento: se registra una vez y se respeta la decisión.

---

## 3. Diseño

### 3.1 Una herramienta aparte, nunca una bandera

`add_public_reply`, separada de `add_internal_note`. **No** se añade un booleano `public` a la
herramienta que ya existe.

La razón es concreta: un booleano en una herramienta que un agente llama cien veces al día es
exactamente el mecanismo por el que se manda un correo a un cliente por accidente. Separadas, el
agente tiene que **elegir la herramienta de enviar correo**, su descripción puede decir lo que hace
sin ambigüedad, su rol mínimo es distinto, su auditoría es distinta y sus límites son distintos.

### 3.2 Los cerrojos que quedan

El owner retiró la liberación humana. Estos no dependen de una persona y se quedan:

1. **Interruptor global, apagado por defecto.** Sin él, la herramienta no se registra. Una
   instalación que no lo enciende no cambia en nada.
2. **Permiso por identidad, no solo por rol.** No basta ser `orchestrator`: la identidad necesita
   la capacidad explícita. Es la misma lógica de D-49: dos agentes del mismo rol no tienen por qué
   poder lo mismo.
3. **Límite de frecuencia por ticket y por cliente.** Una respuesta pública por ticket cada N
   minutos, y un techo por cliente y por día. Esto es lo que impide que un bucle, un reintento mal
   hecho o una inyección manden cincuenta correos. Sin puerta humana, este cerrojo deja de ser un
   lujo.
4. **Auditoría de cada envío**, con la identidad, el ticket, el cliente y el **hash** del texto,
   nunca el texto. La auditoría del MCP no guarda contenido y eso no cambia.
5. **Nada de cambios de estado en la misma operación.** Enviar no resuelve, no cierra y no asigna.
   Una cosa a la vez, como el resto del MCP.
6. **Lista blanca de clientes, disponible y vacía significa «todos los del alcance».** El owner
   eligió «cualquier ticket en alcance», así que el valor por defecto no restringe; el cerrojo
   existe para cuando lo quiera usar.

### 3.3 El lado de la lectura

`get_ticket` gana una bandera explícita, por ejemplo `include_public`, que hay que pedir y que por
defecto está apagada. Con ella, devuelve también las respuestas públicas, marcadas como dato no
confiable igual que el texto interno.

Lo que **no** cambia: `ticket_url` y `ticket_url_key` siguen sin salir nunca (S-06), y la lectura
sigue filtrada por campos permitidos (C-11).

### 3.4 Lo que el resultado tiene que decir

El resultado de un envío debe decir que **se envió correo** y a cuántos destinatarios, porque el
llamante tiene que saber que acaba de hacer algo irreversible. Si ITFlow no permite saber el número
de destinatarios sin leer datos del cliente, se dice que se envió y no se inventa el número.

Y el resultado no puede afirmar que el correo **llegó**: ITFlow lo entrega al SMTP. Confirmar el
envío no es confirmar la entrega, y la diferencia se dice en vez de disimularla.

---

## 4. Las pruebas, y las negativas primero

`assert_no_customer_contact` **sigue siendo el valor por defecto de toda la suite**. Las treinta
pruebas que lo usan no se tocan: ninguna otra herramienta puede contactar a un cliente, y eso hay
que seguir demostrándolo.

Encima de eso, un conjunto nuevo y pequeño:

- sin el interruptor global, la herramienta **no está registrada**;
- con el interruptor y **sin** la capacidad de la identidad, se rechaza, y el rechazo queda
  **auditado** (ERR-051 trata exactamente de esto);
- un rol por debajo del mínimo se rechaza y queda auditado;
- un ticket fuera del alcance responde `not_found`, no «prohibido»;
- el límite de frecuencia rechaza el segundo envío y lo dice con `retryable`;
- un envío correcto produce **exactamente un** evento de contacto con el cliente en el doble, y
  ninguna otra herramienta produce ninguno;
- `include_public` apagado no devuelve texto del cliente, y encendido lo devuelve marcado como no
  confiable;
- el texto del cliente nunca llega a la auditoría.

---

## 5. Lo que hay que reescribir, no borrar

- **S-07** en [SECURITY.md](SECURITY.md) se sustituye por una regla más estrecha y verdadera: un
  mensaje hacia fuera exige el interruptor global, la capacidad de la identidad y el límite de
  frecuencia, cada uno auditado; ninguna otra herramienta contacta a un cliente; y no hay SMS.
- **R-12** en [PROJECT_MANAGEMENT.md](PROJECT_MANAGEMENT.md) pasa de «abierto» a **aceptado por
  decisión del owner**, con el enlace a este documento.
- La frase «Never send customer communications» aparece en descripciones de herramientas que
  **siguen siendo verdad**. Solo se corrige donde deje de serlo, y en ningún caso se borra de las
  que no envían nada.

---

## 6. Decisiones pendientes para cuando se implemente

1. El valor del límite de frecuencia por ticket y del techo diario por cliente.
2. Si el agente puede responder públicamente en un ticket que **él no abrió**.
3. Si se registra una firma al pie que diga que la respuesta la escribió un agente. El arquitecto
   lo recomienda: es honesto con el cliente final y no cuesta nada.
