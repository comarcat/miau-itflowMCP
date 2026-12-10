"""Acceptance checks for the fake's closed endpoint surface and key quirks."""

import httpx
import pytest
from tests.fakes.itflow import FakeITFlow

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint


@pytest.mark.anyio
async def test_every_contract_endpoint_is_mounted() -> None:
    fake = FakeITFlow()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app), base_url="http://fake"
    ) as client:
        for endpoint in ReadEndpoint:
            response = await client.get("/api/v1/" + endpoint.value)
            assert response.status_code == 200
        for endpoint in WriteEndpoint:
            response = await client.post("/api/v1/" + endpoint.value, json={})
            assert response.status_code == 200
    assert len(fake.requests) == len(ReadEndpoint) + len(WriteEndpoint)


@pytest.mark.anyio
async def test_creation_shape_versions_contacts_and_noop_update() -> None:
    fake = FakeITFlow()
    project = fake.seed_project(project_id=1, project_client_id=0)
    ticket = fake.seed_ticket(
        ticket_id=1, ticket_subject="unchanged", ticket_client_id=0, ticket_project_id=1
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app), base_url="http://fake"
    ) as client:
        created = (
            await client.post("/api/v1/projects/create.php", json={"project_name": "New"})
        ).json()
        assert created["count"] == "1"
        noop = (
            await client.post(
                "/api/v1/tickets/update.php",
                json={"ticket_id": ticket["ticket_id"], "ticket_subject": "unchanged"},
            )
        ).json()
        assert noop["success"] == "False"
        document = fake.seed(
            "documents",
            document_id=1,
            document_name="Internal",
            document_client_id=0,
            document_content="old",
        )
        updated = (
            await client.post(
                "/api/v1/documents/update.php",
                json={
                    "document_id": document["document_id"],
                    "document_client_id": 0,
                    "document_content": "new",
                },
            )
        ).json()
        assert updated["success"] == "True"
        assert len(fake.rows["documents"][0]["document_versions"]) == 1
        assert project["project_client_id"] == 0


@pytest.mark.anyio
async def test_gate_completion_and_resolve_quirks() -> None:
    fake = FakeITFlow()
    ticket = fake.seed_ticket(ticket_id=7, ticket_client_id=0, ticket_resolved_at=None)
    fake.seed_task(task_id=8, task_ticket_id=7, ticket_client_id=0)
    fake.seed("task_approvals", approval_id=9, approval_task_id=8, approval_status="pending")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app), base_url="http://fake"
    ) as client:
        assert (await client.post("/api/v1/tasks/complete.php", json={"task_id": 8})).json()[
            "success"
        ] == "False"
        fake.human_approve(9)
        assert (await client.post("/api/v1/tasks/complete.php", json={"task_id": 8})).json()[
            "success"
        ] == "True"
        assert any("automatically" in str(r) for r in fake.rows["ticket_replies"])
        fake.seed_task(task_id=10, task_ticket_id=7, ticket_client_id=0)
        assert (
            await client.post("/api/v1/tickets/resolve.php", json={"ticket_id": 7, "client_id": 0})
        ).json()["success"] == "True"
        assert ticket["ticket_resolved_at"] is not None


@pytest.mark.anyio
async def test_fault_modes_and_customer_events() -> None:
    fake = FakeITFlow()
    fake.inject_fault("projects/read.php", "429", "5xx", "invalid_json", "cloudflare", "404")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app), base_url="http://fake"
    ) as client:
        statuses = [(await client.get("/api/v1/projects/read.php")).status_code for _ in range(5)]
        assert statuses == [429, 503, 200, 502, 404]
        fake.inject_fault("tickets/create.php", "timeout_before")
        with pytest.raises(TimeoutError):
            await client.post("/api/v1/tickets/create.php", json={"ticket_subject": "x"})
        fake.inject_fault("tickets/create.php", "timeout_after")
        with pytest.raises(TimeoutError):
            await client.post("/api/v1/tickets/create.php", json={"ticket_subject": "x"})
    assert len(fake.rows["tickets"]) == 1
    fake._write(WriteEndpoint.TASK_APPROVALS_CREATE, {"approval_scope": "client"})
    assert fake.customer_events
