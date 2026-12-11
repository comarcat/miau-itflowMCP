# Tool test kit

`ToolKit` builds the real configuration, ITFlow client, SQLite database, policy,
runner, MCP server and SDK client around one `FakeITFlow`. It is asynchronous and
reopenable: `await kit.reopen()` keeps the same database and fake while rebuilding
all clients and services.

```python
async with ToolKit(tmp_path, role="reader", scopes={"client_ids": [17]}) as kit:
    ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_subject="Synthetic")
    result = await kit.call("get_ticket", ticket_id=ticket["ticket_id"])
    assert result.ok
```

```python
async with ToolKit(tmp_path, role="orchestrator") as kit:
    ticket = kit.fake.seed_ticket(ticket_client_id=17, ticket_project_id=71)
    case = MutationCase(
        "change_ticket",
        {
            "ticket_id": ticket["ticket_id"],
            "operation_id": "example-operation-001",
            "subject": "Changed",
        },
        1,
        lambda fake: ticket,
        lambda fake, seeded: sum(
            row["ticket_subject"] == "Changed" for row in fake.rows["tickets"]
        ),
    )
    await replay(kit, case)  # shared checks live in tests.toolkit.checks
```

Use `FakeITFlow.inject_fault(endpoint, fault, nth=1, times=1, after=False,
persistent=False, retry_after=30)` to model endpoint faults. Every request (with the
API key redacted) is in `fake.requests`, including response status and applied fault.
Customer contact entries are in `fake.customer_events`; `fake.assert_no_customer_contact()`
also checks public replies and client-visible documents. Fake human actions include
`human_approve`, `human_change_ticket`, and `human_close_ticket`. Set `loopback=True`
to exercise the network stack; default tests use `httpx.ASGITransport`.
