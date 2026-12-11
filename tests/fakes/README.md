# Fake ITFlow

`FakeITFlow` is an in-memory ASGI app for endpoint tests. The snippets below
can be pasted into the corresponding synchronous or asynchronous pytest test;
the HTTP examples run inside an async test function.

## Seed records

```python
from tests.fakes.itflow import FakeITFlow

fake = FakeITFlow()
client = fake.seed_client(name="Invented Client")
contact = fake.seed_contact(client["client_id"], name="Invented Contact")
agent = fake.seed_agent(name="Invented Agent")
ticket = fake.seed_ticket(
    ticket_client_id=client["client_id"], ticket_contact_id=contact["contact_id"]
)
task = fake.seed_task(task_ticket_id=ticket["ticket_id"], task_name="Invented task")
reply = fake.seed_reply(ticket["ticket_id"], ticket_reply="Internal note")
approval = fake.seed_approval(task["task_id"])
document = fake.seed_document(document_name="Invented document", document_client_id=0)
fake.seed_project_template(
    30,
    [
        {
            "subject": "Template ticket",
            "details": "Work",
            "priority": "High",
            "agent": agent["user_id"],
            "tasks": [{"name": "Template task", "order": 1}],
        }
    ],
)
```

Other basic entities can be created with `seed(table, **columns)`. Each seed
helper returns the mutable in-memory row so a test can inspect later changes.

## ASGI transport

```python
import httpx

transport = httpx.ASGITransport(app=fake.app)
async with httpx.AsyncClient(
    transport=transport,
    base_url="http://fake",
    headers={"X-API-Key": fake.api_key},
) as client:
    response = await client.get("/api/v1/tickets/read.php")
```

The same app can be used as the production client transport with
`HttpxITFlowApi(settings, transport=httpx.ASGITransport(app=fake.app))`.

## Fault injection

Faults target a closed-enum endpoint and are validated when configured. `nth`
counts calls from the time of configuration; `times` repeats the fault that
many times; `persistent=True` keeps applying it. `after=True` applies a write
before returning the fault. A 429 fault can set its response header with
`retry_after`.

```python
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint

fake.inject_fault(ReadEndpoint.CLIENTS, "5xx", nth=2, times=3)
fake.inject_fault(WriteEndpoint.TICKETS_CREATE, "read_timeout", after=True)
fake.inject_fault(ReadEndpoint.DOCUMENTS, "404", persistent=True)
fake.inject_fault(ReadEndpoint.TICKETS, "429", retry_after=8)
```

For loopback behavior, including real hanging reads and closed responses, use
the context manager; it stops its temporary Uvicorn server on exit:

```python
async with fake.loopback() as base_url:
    async with httpx.AsyncClient(
        base_url=base_url,
        headers={"X-API-Key": fake.api_key},
    ) as client:
        response = await client.get("/api/v1/clients/read.php")
```

## Logs, customer events, and human actions

`requests` records every request with `method`, `path`, `params`, `body`,
redacted `headers`, `response_status`, and the applied `fault` (or `None`).
`customer_events` contains entries such as
`{"kind": "email", "source": "public_reply", "reply_id": 1}`,
`{"kind": "sms", "source": "resolve", "ticket_id": 1}`, and
`{"kind": "client_visible_document", "document_id": 1}`. Use
`fake.assert_no_customer_contact()` to fail if a mail/SMS/document event or any
Public reply/client-visible document could reach a customer, even when a
Public reply's ticket has no contact.

Tests can model actions unavailable to the MCP with `human_approve(id)`,
`human_approve(id, declined=True)`, `human_change_ticket(id, **changes)`,
`human_close_ticket(id)`, or `human_close_ticket_unresolved(id)`. Unknown IDs
raise `KeyError`; ID arguments follow PHP-style integer conversion.
