"""PHP-derived behavior checks for the fake API."""

from contextlib import asynccontextmanager

import httpx
import pytest
from tests.fakes.itflow import CREATE_FAILURE, ENDPOINTS, UPDATE_FAILURE, FakeITFlow

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint


@asynccontextmanager
async def api(fake: FakeITFlow):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app),
        base_url="http://fake",
        headers={"X-API-Key": fake.api_key},
    ) as client:
        yield client


@pytest.mark.anyio
async def test_each_endpoint_has_a_real_handler_not_permissive_empty_write():
    fake = FakeITFlow()
    assert {e.value for e in (*ReadEndpoint, *WriteEndpoint)} == ENDPOINTS
    async with api(fake) as c:
        for endpoint in ReadEndpoint:
            response = await c.get("/api/v1/" + endpoint.value)
            if endpoint is ReadEndpoint.CREDENTIALS:
                assert response.content == b""
                continue
            if endpoint is ReadEndpoint.TASKS:
                assert response.status_code == 400
            else:
                assert response.json()["success"] == "False"
        for endpoint in WriteEndpoint:
            response = await c.post("/api/v1/" + endpoint.value, json={})
            if endpoint in {
                WriteEndpoint.CREDENTIALS_CREATE,
                WriteEndpoint.CREDENTIALS_UPDATE,
            }:
                assert response.content == b""
                continue
            assert response.json()["success"] == "False"
            assert "count" not in response.json()


@pytest.mark.anyio
async def test_entity_columns_create_response_shapes_and_client_id_defaults():
    f = FakeITFlow()
    f.seed("clients", client_id=7, client_name="Fixture")
    _ = f.seed_ticket(ticket_id=3, ticket_client_id=7, ticket_contact_id=8)
    async with api(f) as c:
        project = (
            await c.post(
                "/api/v1/projects/create.php",
                json={"project_name": "P", "client_id": 7, "unknown_field": "ignored"},
            )
        ).json()
        assert (
            project["project_reference"]
            and project["tickets_raised"] == 0
            and project["count"] == "1"
        )
        ticket = (
            await c.post(
                "/api/v1/tickets/create.php",
                json={"ticket_subject": "S", "client_id": 7, "ticket_project_id": 1},
            )
        ).json()
        assert (
            "ticket_reference" in ticket
            and "ticket_url" in ticket
            and ticket["data"][0].keys() == {"insert_id"}
        )
        task = (
            await c.post("/api/v1/tasks/create.php", json={"ticket_id": 3, "task_name": "Task"})
        ).json()
        assert f.rows["tasks"][-1]["task_ticket_id"] == 3 and task["success"] == "True"
        assert "ticket_client_id" not in f.rows["tasks"][-1]
        gate = (
            await c.post(
                "/api/v1/task_approvals/create.php",
                json={"task_id": task["data"][0]["insert_id"], "approval_scope": "internal"},
            )
        ).json()
        assert f.rows["task_approvals"][-1]["approval_task_id"] == task["data"][0]["insert_id"]
        assert f.rows["task_approvals"][-1]["approval_status"] == "pending" and "emailed" in gate
        assert "ticket_client_id" not in f.rows["task_approvals"][-1]
        reply = (
            await c.post(
                "/api/v1/ticket_replies/create.php",
                json={"ticket_id": 3, "client_id": 7, "ticket_reply": "n"},
            )
        ).json()
        assert (
            f.rows["ticket_replies"][-1]["ticket_reply_ticket_id"] == 3
            and reply["success"] == "True"
        )
        assert "ticket_client_id" not in f.rows["ticket_replies"][-1]
        doc = (
            await c.post(
                "/api/v1/documents/create.php",
                json={"document_name": "D", "document_content": "text", "client_id": 7},
            )
        ).json()
        assert f.rows["documents"][-1]["document_client_id"] == 7 and doc["success"] == "True"


@pytest.mark.anyio
async def test_write_scope_exactness_and_zero_means_no_filter_for_related_endpoints():
    f = FakeITFlow()
    f.seed("clients", client_id=9, client_name="F")
    _ = f.seed_project(project_id=4, project_client_id=9)
    _ = f.seed_ticket(ticket_id=5, ticket_client_id=9, ticket_project_id=4, ticket_contact_id=2)
    _ = f.seed_task(task_id=6, task_ticket_id=5, ticket_client_id=9)
    _ = f.seed(
        "documents", document_id=7, document_client_id=9, document_name="D", document_content="old"
    )
    async with api(f) as c:
        assert (
            await c.post(
                "/api/v1/tickets/update.php",
                json={"ticket_id": 5, "client_id": 0, "ticket_subject": "x"},
            )
        ).json()["success"] == "False"
        assert (
            await c.post(
                "/api/v1/tickets/update.php",
                json={"ticket_id": 5, "client_id": 9, "ticket_subject": "x"},
            )
        ).json()["success"] == "True"
        assert (
            await c.post("/api/v1/tickets/resolve.php", json={"ticket_id": 5, "client_id": 0})
        ).json()["success"] == "False"
        assert (
            await c.post(
                "/api/v1/documents/update.php",
                json={"document_id": 7, "client_id": 0, "document_name": "x"},
            )
        ).json()["success"] == "False"
        assert (
            await c.post("/api/v1/tasks/update.php", json={"task_id": 6, "task_name": "ok"})
        ).json()["success"] == "True"
        assert (
            await c.post(
                "/api/v1/task_approvals/create.php",
                json={"task_id": 6, "client_id": 0, "approval_scope": "internal"},
            )
        ).json()["success"] == "True"
        assert (
            await c.post(
                "/api/v1/ticket_replies/create.php",
                json={"ticket_id": 5, "client_id": 0, "ticket_reply": "x"},
            )
        ).json()["success"] == "True"


@pytest.mark.anyio
async def test_task_read_id_or_ticket_id_join_is_fresh_and_never_mutates_rows():
    f = FakeITFlow()
    f.seed_task(task_id=12, task_ticket_id=22, ticket_client_id=0)
    f.seed_task(task_id=22, task_ticket_id=99, ticket_client_id=0, task_name="ID is not ticket")
    gate = f.seed("task_approvals", approval_id=1, approval_task_id=12, approval_status="pending")
    f.seed_task(task_id=13, task_ticket_id=22, ticket_client_id=0, task_name="Second")
    async with api(f) as c:
        by_ticket = (
            await c.get(
                "/api/v1/tasks/read.php", params={"ticket_id": "22tail", "limit": 1, "offset": 1}
            )
        ).json()
        assert {item["task_id"] for item in by_ticket["data"]} == {"12", "13"}
        assert (await c.get("/api/v1/tasks/read.php", params={"ticket_id": 12})).json()[
            "message"
        ] == "No resource (for this client and company) with the specified parameter(s)."
        row12 = next(item for item in by_ticket["data"] if item["task_id"] == "12")
        assert row12["approvals"][0]["approval_status"] == "pending"
        assert row12["approvals"][0]["approval_id"] == "1"
        before = dict(f.rows["tasks"][0])
        f.human_approve(1)
        by_task = (await c.get("/api/v1/tasks/read.php", params={"task_id": "12bad"})).json()
        assert by_task["data"][0]["approvals"][0]["approval_status"] == "approved"
        assert f.rows["tasks"][0] == before and gate["approval_status"] == "approved"


@pytest.mark.anyio
async def test_reads_page_filter_status_include_archived_and_no_rows_shape():
    f = FakeITFlow()
    for i in range(1, 5):
        f.seed_ticket(ticket_id=i, ticket_client_id=0, ticket_status=i, ticket_reply_id=i)
    f.seed(
        "ticket_replies", ticket_reply_id=1, ticket_reply_ticket_id=1, ticket_reply_type="Internal"
    )
    f.seed(
        "ticket_replies",
        ticket_reply_id=2,
        ticket_reply_ticket_id=1,
        ticket_reply_type="Public",
        ticket_reply_archived_at="old",
    )
    f.seed("documents", document_id=1, document_client_id=0, document_archived_at="old")
    async with api(f) as c:
        rows = (await c.get("/api/v1/tickets/read.php", params={"limit": 2, "offset": 1})).json()[
            "data"
        ]
        assert [r["ticket_id"] for r in rows] == ["2", "3"]
        one = (await c.get("/api/v1/tickets/read.php", params={"ticket_id": "1"})).json()["data"][0]
        assert one["ticket_status_name"] == "New" and one["ticket_url_key"]
        assert (
            len(
                (
                    await c.get(
                        "/api/v1/ticket_replies/read.php",
                        params={"ticket_id": 1, "type": "Internal"},
                    )
                ).json()["data"]
            )
            == 1
        )
        assert (
            len(
                (
                    await c.get(
                        "/api/v1/ticket_replies/read.php",
                        params={"ticket_id": 1, "include_archived": 1},
                    )
                ).json()["data"]
            )
            == 2
        )
        empty = (await c.get("/api/v1/documents/read.php")).json()
        assert empty.keys() == {"success", "message"}
        assert (await c.get("/api/v1/tasks/read.php")).status_code == 400


@pytest.mark.anyio
async def test_create_and_update_validation_messages_and_silent_ticket_normalization():
    f = FakeITFlow()
    f.seed("clients", client_id=5, client_name="F")
    f.seed_project(project_id=1)
    t = f.seed_ticket(
        ticket_id=1,
        ticket_client_id=5,
        ticket_subject="before",
        ticket_details="a",
        ticket_priority="High",
    )
    async with api(f) as c:
        cases = [
            ("/projects/create.php", {}, "A project needs a name"),
            (
                "/projects/create.php",
                {"project_name": "P", "client_id": 99},
                "There is no client 99",
            ),
            ("/tickets/create.php", {}, "Auth success but insert query failed"),
            ("/tasks/create.php", {"ticket_id": 1, "task_name": ""}, "A task needs a name"),
            ("/projects/update.php", {"project_id": 1}, "Send at least one"),
        ]
        for path, body, message in cases:
            assert message in (await c.post("/api/v1" + path, json=body)).json()["message"]
        bad = (
            await c.post(
                "/api/v1/tickets/create.php",
                json={"ticket_subject": "X", "ticket_priority": "garbage", "ticket_details": "a"},
            )
        ).json()
        created = f.rows["tickets"][-1]
        assert created["ticket_priority"] == "Medium" and created["ticket_details"] == "a<br>"
        assert bad["ticket_url"] and "ticket_url_key" not in bad
        invalid_agent = (
            await c.post(
                "/api/v1/tickets/create.php",
                json={"ticket_subject": "Unassigned", "ticket_assigned_to": 999},
            )
        ).json()
        assert invalid_agent["success"] == "True"
        assert f.rows["tickets"][-1]["ticket_assigned_to"] == 0
        assert f.rows["tickets"][-1]["ticket_status"] == 1
        nochange = (
            await c.post(
                "/api/v1/tickets/update.php",
                json={"ticket_id": 1, "client_id": 5, "ticket_subject": "before"},
            )
        ).json()
        assert nochange["message"] == UPDATE_FAILURE
        await c.post(
            "/api/v1/tickets/update.php",
            json={"ticket_id": 1, "client_id": 5, "ticket_details": "b"},
        )
        assert t["ticket_details"] == "b<br>"


@pytest.mark.anyio
async def test_tasks_gates_completed_and_declined_and_completion_note_exact_text():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0)
    _ = f.seed_task(task_id=2, task_ticket_id=1, ticket_client_id=0, task_name="Do thing")
    _ = f.seed("task_approvals", approval_id=3, approval_task_id=2, approval_status="pending")
    async with api(f) as c:
        waiting = (await c.post("/api/v1/tasks/complete.php", json={"task_id": 2})).json()
        assert waiting["message"] == "Task Do thing is waiting for approval."
        f.human_approve(3, declined=True)
        declined = (await c.post("/api/v1/tasks/complete.php", json={"task_id": 2})).json()
        assert "approval was declined" in declined["message"]
        f.human_approve(3)
        assert (await c.post("/api/v1/tasks/complete.php", json={"task_id": 2})).json()[
            "success"
        ] == "True"
        assert f.rows["ticket_replies"][-1]["ticket_reply"] == "Completed Task - Do thing"
        assert (await c.post("/api/v1/tasks/complete.php", json={"task_id": 2})).json()[
            "message"
        ] == "Task Do thing is done already."


@pytest.mark.anyio
async def test_document_versions_do_not_nest_and_resolve_changes_status_refuses_repeat():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0)
    doc = f.seed(
        "documents",
        document_id=1,
        document_client_id=0,
        document_name="before",
        document_content="old",
    )
    async with api(f) as c:
        await c.post(
            "/api/v1/documents/update.php",
            json={"document_id": 1, "client_id": 0, "document_name": "middle"},
        )
        await c.post(
            "/api/v1/documents/update.php",
            json={"document_id": 1, "client_id": 0, "document_name": "after"},
        )
        assert len(doc["document_versions"]) == 2 and all(
            "document_versions" not in x for x in doc["document_versions"]
        )
        assert (
            await c.post("/api/v1/tickets/resolve.php", json={"ticket_id": 1, "client_id": 0})
        ).json()["count"] == 1
        assert f.rows["tickets"][0]["ticket_status"] == 4
        assert (
            await c.post("/api/v1/tickets/resolve.php", json={"ticket_id": 1, "client_id": 0})
        ).json()["success"] == "False"


@pytest.mark.anyio
async def test_customer_events_follow_contact_settings_and_gates_are_not_publicly_approved():
    f = FakeITFlow()
    f.seed("clients", client_id=8, client_name="F")
    _ = f.seed_project(project_id=1, project_client_id=8, project_contact_id=77)
    _ = f.seed_ticket(ticket_id=2, ticket_client_id=8, ticket_contact_id=77)
    _ = f.seed_task(task_id=3, task_ticket_id=2, ticket_client_id=8)
    f.seed_ticket(ticket_id=9, ticket_client_id=8, ticket_contact_id=77)
    async with api(f) as c:
        await c.post(
            "/api/v1/tickets/create.php",
            json={
                "ticket_subject": "Notify",
                "client_id": 8,
                "ticket_contact_id": 77,
                "ticket_notify": 1,
            },
        )
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={
                "ticket_id": 2,
                "client_id": 8,
                "ticket_reply": "public",
                "ticket_reply_type": "Public",
            },
        )
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 9, "client_id": 8, "ticket_reply": "status", "ticket_status": 2},
        )
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 9, "client_id": 8, "ticket_reply": "resolved", "ticket_status": 4},
        )
        await c.post(
            "/api/v1/task_approvals/create.php", json={"task_id": 3, "approval_scope": "client"}
        )
        await c.post("/api/v1/tickets/resolve.php", json={"ticket_id": 2, "client_id": 8})
        events = {e["source"] for e in f.customer_events}
        assert {
            "ticket_notify",
            "public_reply",
            "reply_status_4",
            "resolve",
            "client_approval",
        } <= events
        await c.post(
            "/api/v1/documents/create.php",
            json={"document_name": "Visible", "document_content": "x", "client_id": 8},
        )
        assert f.customer_events[-1]["kind"] == "client_visible_document"
    safe = FakeITFlow(sms_enabled=False, client_notifications_enabled=False)
    safe.seed_ticket(ticket_id=1, ticket_client_id=8, ticket_contact_id=9)
    async with api(safe) as c:
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={
                "ticket_id": 1,
                "client_id": 8,
                "ticket_reply": "x",
                "ticket_reply_type": "Public",
            },
        )
    assert safe.customer_events == []


@pytest.mark.anyio
async def test_auth_permissions_methods_path_redaction_and_fault_controls():
    f = FakeITFlow()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=f.app), base_url="http://fake"
    ) as c:
        assert (await c.get("/api/v1/clients/read.php")).status_code == 401
        assert (
            await c.get("/api/v1/not/real", headers={"X-API-Key": f.api_key})
        ).status_code == 404
        assert (
            await c.post("/api/v1/clients/read.php", headers={"X-API-Key": f.api_key}, json={})
        ).status_code == 405
    async with api(f) as c:
        await c.get("/api/v1/clients/read.php")
    assert f.requests[-1]["headers"]["x-api-key"] == "[REDACTED]"
    assert any(r["path"] == "not/real" for r in f.requests)
    denied = FakeITFlow(permission_mode=True)
    async with api(denied) as c:
        assert (await c.get("/api/v1/clients/read.php")).status_code == 403
    f = FakeITFlow()
    with pytest.raises(ValueError, match="Unknown"):
        f.inject_fault("bad/path", "401")
    with pytest.raises(ValueError, match="Unknown"):
        f.inject_fault(ReadEndpoint.CLIENTS, "bogus")


@pytest.mark.anyio
async def test_ticket_cc_read_shape_and_status_change_mail_recipients():
    fake = FakeITFlow()
    ticket = fake.seed_ticket(ticket_id=1, ticket_client_id=8, ticket_contact_id=0)
    fake.seed_ticket_cc(
        ticket["ticket_id"], ticket_cc_name="Watcher", ticket_cc_email="watcher@example.invalid"
    )
    async with api(fake) as client:
        response = await client.get("/api/v1/tickets/read.php", params={"ticket_id": 1})
        row = response.json()["data"][0]
        assert row["ticket_ccs"] == [
            {
                "ticket_cc_id": "1",
                "ticket_cc_name": "Watcher",
                "ticket_cc_email": "watcher@example.invalid",
            }
        ]
        await client.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 1, "client_id": 8, "ticket_reply": "private", "ticket_status": 2},
        )
    assert any(event["source"] == "ticket_status_change" for event in fake.customer_events)
    with pytest.raises(AssertionError):
        fake.assert_no_customer_contact()

    contact_fake = FakeITFlow()
    contact_fake.seed_ticket(ticket_id=2, ticket_client_id=8, ticket_contact_id=55)
    async with api(contact_fake) as client:
        await client.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 2, "client_id": 8, "ticket_reply": "private", "ticket_status": 2},
        )
    assert any(event["source"] == "ticket_status_change" for event in contact_fake.customer_events)
    with pytest.raises(AssertionError):
        contact_fake.assert_no_customer_contact()

    colleague_fake = FakeITFlow()
    colleague_fake.seed_ticket(ticket_id=3, ticket_client_id=8, ticket_contact_id=0)
    colleague_fake.seed_contact(
        8, contact_id=66, contact_company_ticket_emails="all", contact_primary=1
    )
    async with api(colleague_fake) as client:
        await client.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 3, "client_id": 8, "ticket_reply": "private", "ticket_status": 2},
        )
    assert any(
        event["source"] == "ticket_status_change" for event in colleague_fake.customer_events
    )
    with pytest.raises(AssertionError):
        colleague_fake.assert_no_customer_contact()


@pytest.mark.anyio
async def test_human_helpers_raise_and_php_intval_and_fault_after_write_is_read_timeout():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0)
    with pytest.raises(KeyError):
        f.human_approve(999)
    with pytest.raises(KeyError):
        f.human_close_ticket(999)
    with pytest.raises(KeyError):
        f.human_change_ticket("999noise", ticket_subject="missing")
    async with api(f) as c:
        got = (await c.get("/api/v1/tickets/read.php", params={"ticket_id": "1trailing"})).json()
        assert got["data"][0]["ticket_id"] == "1"
        f.human_change_ticket("1tail", ticket_subject="Human change")
        assert f.rows["tickets"][0]["ticket_subject"] == "Human change"
        f.human_close_ticket("1suffix")
        assert f.rows["tickets"][0]["ticket_status"] == 5
        assert f.rows["tickets"][0]["ticket_closed_at"]
        assert f.rows["tickets"][0]["ticket_resolved_at"]
        assert f.rows["tickets"][0]["ticket_closed_by"] == 1
        assert f.rows["ticket_replies"][-1] == {
            "ticket_reply": "Ticket closed.",
            "ticket_reply_type": "Internal",
            "ticket_reply_time_worked": "00:00:00",
            "ticket_reply_by": 1,
            "ticket_reply_ticket_id": 1,
            "ticket_reply_id": 1,
            "ticket_reply_created_at": "2026-12-10 00:00:00",
            "ticket_reply_updated_at": None,
        }
        f.inject_fault(WriteEndpoint.TICKETS_CREATE, "connect_timeout")
        with pytest.raises(httpx.ConnectTimeout):
            await c.post("/api/v1/tickets/create.php", json={"ticket_subject": "not applied"})
        assert not any(r.get("ticket_subject") == "not applied" for r in f.rows["tickets"])
        f.inject_fault(WriteEndpoint.TICKETS_CREATE, "read_timeout", after=True)
        with pytest.raises(httpx.ReadTimeout):
            await c.post("/api/v1/tickets/create.php", json={"ticket_subject": "applied"})
    assert any(r.get("ticket_subject") == "applied" for r in f.rows["tickets"])


@pytest.mark.anyio
async def test_template_contact_and_reply_coercion_match_php_models():
    f = FakeITFlow()
    f.seed("clients", client_id=4, client_name="Fixture")
    f.seed_project(project_id=1, project_client_id=4, project_contact_id=44)
    f.seed_ticket(ticket_id=2, ticket_client_id=4, ticket_contact_id=44)
    async with api(f) as c:
        with pytest.raises(RuntimeError, match="not modelled"):
            await c.post(
                "/api/v1/tickets/create.php",
                json={
                    "ticket_subject": "templated",
                    "client_id": 4,
                    "ticket_project_id": 1,
                    "ticket_template_id": 201,
                },
            )
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={
                "ticket_id": 2,
                "client_id": 4,
                "ticket_reply": "time",
                "ticket_reply_type": "nonsense",
                "ticket_reply_time_worked": "99:99:99",
            },
        )
    assert f.customer_events == []
    reply = f.rows["ticket_replies"][0]
    assert (
        reply["ticket_reply_type"] == "Internal" and reply["ticket_reply_time_worked"] == "00:00:00"
    )


@pytest.mark.anyio
async def test_create_validation_for_closed_resolved_and_approval_contract():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0, ticket_resolved_at="done")
    f.seed_ticket(ticket_id=2, ticket_client_id=0, ticket_closed_at="done", ticket_status=5)
    f.seed_task(
        task_id=3,
        task_ticket_id=1,
        ticket_client_id=0,
        task_completed_at="done",
        task_name="Finished",
    )
    f.seed_ticket(ticket_id=8, ticket_client_id=0)
    f.seed_task(task_id=4, task_ticket_id=8, ticket_client_id=0, task_name="Active")
    f.seed_task(
        task_id=5,
        task_ticket_id=8,
        ticket_client_id=0,
        task_completed_at="done",
        task_name="Completed",
    )
    async with api(f) as c:
        assert (
            "resolved"
            in (
                await c.post("/api/v1/tasks/create.php", json={"ticket_id": 1, "task_name": "x"})
            ).json()["message"]
        )
        assert (
            "closed"
            in (
                await c.post("/api/v1/tasks/create.php", json={"ticket_id": 2, "task_name": "x"})
            ).json()["message"]
        )
        assert (
            "resolved - reopen it"
            in (
                await c.post(
                    "/api/v1/task_approvals/create.php",
                    json={"task_id": 3, "approval_scope": "internal"},
                )
            ).json()["message"]
        )
        assert (
            "done already"
            in (
                await c.post(
                    "/api/v1/task_approvals/create.php",
                    json={"task_id": 5, "approval_scope": "internal"},
                )
            ).json()["message"]
        )
        assert (
            "approval_scope"
            in (
                await c.post(
                    "/api/v1/task_approvals/create.php",
                    json={"task_id": 4, "approval_scope": "bogus"},
                )
            ).json()["message"]
        )
        assert (
            "approval_type"
            in (
                await c.post(
                    "/api/v1/task_approvals/create.php",
                    json={"task_id": 4, "approval_scope": "internal", "approval_type": "billing"},
                )
            ).json()["message"]
        )
        assert (
            "approval_required_user_id"
            in (
                await c.post(
                    "/api/v1/task_approvals/create.php",
                    json={
                        "task_id": 4,
                        "approval_scope": "internal",
                        "approval_type": "specific",
                        "approval_required_user_id": 999,
                    },
                )
            ).json()["message"]
        )


@pytest.mark.anyio
async def test_faults_hit_exact_nth_call_and_return_expected_transport_signals():
    f = FakeITFlow()
    async with api(f) as c:
        f.inject_fault(ReadEndpoint.CLIENTS, "429", nth=2)
        assert (await c.get("/api/v1/clients/read.php")).status_code == 200
        limited = await c.get("/api/v1/clients/read.php")
        assert limited.status_code == 429 and limited.headers["retry-after"] == "30"
        for fault, status in [
            ("401", 401),
            ("403", 403),
            ("404", 404),
            ("3xx", 302),
            ("5xx", 503),
            ("cloudflare_403", 403),
            ("cloudflare_503", 503),
            *((f"cloudflare_{code}", code) for code in range(520, 527)),
        ]:
            f.inject_fault(ReadEndpoint.CLIENTS, fault)
            assert (await c.get("/api/v1/clients/read.php")).status_code == status
        f.inject_fault(ReadEndpoint.CLIENTS, "invalid_json")
        assert (await c.get("/api/v1/clients/read.php")).text == "{"
        f.inject_fault(ReadEndpoint.CLIENTS, "connect_timeout")
        with pytest.raises(httpx.ConnectTimeout):
            await c.get("/api/v1/clients/read.php")
        f.inject_fault(ReadEndpoint.CLIENTS, "read_timeout")
        with pytest.raises(httpx.ReadTimeout):
            await c.get("/api/v1/clients/read.php")


@pytest.mark.anyio
async def test_project_detail_stats_phases_and_template_sms_only_with_contact():
    f = FakeITFlow()
    f.seed("clients", client_id=9, client_name="Fixture")
    f.seed("contacts", contact_id=5, contact_client_id=9)
    _ = f.seed_project(project_id=1, project_client_id=9, project_contact_id=5)
    f.seed_project_template(2, ticket_count=2)
    f.seed(
        "project_phases",
        project_phase_id=1,
        project_phase_project_id=1,
        project_phase_name="Phase A",
    )
    _ = f.seed_ticket(ticket_id=3, ticket_project_id=1, ticket_client_id=0)
    f.seed_task(task_id=4, task_ticket_id=3, ticket_client_id=0, task_completed_at="done")
    async with api(f) as c:
        created = (
            await c.post(
                "/api/v1/projects/create.php",
                json={
                    "project_name": "Templated",
                    "client_id": 9,
                    "project_template_id": 2,
                    "project_contact_id": 5,
                },
            )
        ).json()
        assert created["tickets_raised"] == 2
        assert len([e for e in f.customer_events if e["source"] == "project_create_template"]) == 2
        await c.post(
            "/api/v1/projects/apply_template.php", json={"project_id": 1, "project_template_id": 2}
        )
        assert len([e for e in f.customer_events if e["source"] == "apply_template"]) == 2
        detail = (await c.get("/api/v1/projects/read.php", params={"project_id": 1})).json()[
            "data"
        ][0]
        assert len(detail["tickets"]) == 3 and detail["phases"][0]["project_phase_id"] == "1"
        assert isinstance(detail["stats"]["tickets"], str)
        assert isinstance(detail["phases"][0]["stats"]["tickets"], str)
        assert {
            "tickets",
            "open",
            "done",
            "overdue",
            "tasks",
            "tasks_done",
            "seconds",
            "billable_seconds",
            "unbilled_seconds",
            "last_activity",
        } <= detail["stats"].keys()


@pytest.mark.anyio
async def test_customer_event_recorder_suppresses_all_contactless_writes():
    f = FakeITFlow()
    f.seed("clients", client_id=3, client_name="Fixture")
    f.seed_project(project_id=1, project_client_id=3, project_contact_id=0)
    f.seed_ticket(ticket_id=2, ticket_client_id=3, ticket_contact_id=0)
    f.seed_task(task_id=3, task_ticket_id=2, ticket_client_id=3)
    async with api(f) as c:
        await c.post(
            "/api/v1/tickets/create.php",
            json={"ticket_subject": "quiet", "client_id": 3, "ticket_notify": 1},
        )
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={
                "ticket_id": 2,
                "client_id": 3,
                "ticket_reply": "public",
                "ticket_reply_type": "Public",
            },
        )
        await c.post("/api/v1/tickets/resolve.php", json={"ticket_id": 2, "client_id": 3})
        await c.post(
            "/api/v1/task_approvals/create.php", json={"task_id": 3, "approval_scope": "client"}
        )
        await c.post(
            "/api/v1/projects/apply_template.php", json={"project_id": 1, "project_template_id": 1}
        )
    assert not f.customer_events


@pytest.mark.anyio
async def test_round_three_project_validation_codes_and_php_sanitization():
    f = FakeITFlow()
    f.seed("clients", client_id=4, client_name="Fictional")
    f.seed("contacts", contact_id=10, contact_client_id=4)
    async with api(f) as c:
        bad_date = await c.post(
            "/api/v1/projects/create.php",
            json={"project_name": "Valid", "project_start": "not-date"},
        )
        assert bad_date.status_code == 400
        assert (
            bad_date.json()["message"]
            == "project_start is a date - 2026-11-05 - or empty for none."
        )
        before_start = await c.post(
            "/api/v1/projects/create.php",
            json={
                "project_name": "Valid",
                "project_start": "2026-12-05",
                "project_due": "2026-12-01",
            },
        )
        assert before_start.status_code == 400
        assert before_start.json()["message"] == "The due date is before the start date."
        manager = await c.post(
            "/api/v1/projects/create.php",
            json={"project_name": "Valid", "project_manager": 999},
        )
        assert manager.status_code == 400 and "active agent" in manager.json()["message"]
        contact = await c.post(
            "/api/v1/projects/create.php",
            json={"project_name": "Valid", "client_id": 4, "project_contact_id": 999},
        )
        assert (
            contact.status_code == 400
            and "one of the client's contacts" in contact.json()["message"]
        )
        blank = await c.post("/api/v1/projects/create.php", json={"project_name": "  <b> </b>"})
        assert blank.status_code == 400
        good = await c.post(
            "/api/v1/projects/create.php",
            json={"project_name": " <b> Invented </b> ", "project_description": " <i>desc</i> "},
        )
        assert good.status_code == 200
        assert f.rows["projects"][-1]["project_name"] == "Invented"
        assert f.rows["projects"][-1]["project_description"] == "desc"
        project_id = f.rows["projects"][-1]["project_id"]
        update = await c.post(
            "/api/v1/projects/update.php",
            json={"project_id": project_id, "project_due": "invalid"},
        )
        assert update.status_code == 400
        assert update.json()["message"] == "project_due is a date - 2026-11-05 - or empty for none."
        f.rows["projects"][-1]["project_archived_at"] = "2026-12-01 00:00:00"
        archived = await c.post(
            "/api/v1/projects/update.php",
            json={"project_id": project_id, "project_name": "New name"},
        )
        assert archived.status_code == 400


@pytest.mark.anyio
async def test_round_three_complete_resolved_allowed_but_update_and_approval_locked():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0, ticket_resolved_at="2026-12-09 12:00:00")
    f.seed_task(task_id=4, task_ticket_id=1, task_name="Resolved task")
    f.seed_ticket(ticket_id=2, ticket_client_id=0, ticket_closed_at="2026-12-09 12:00:00")
    f.seed_task(task_id=5, task_ticket_id=2, task_name="Closed task")
    async with api(f) as c:
        assert (
            await c.post("/api/v1/tasks/update.php", json={"task_id": 4, "task_name": "x"})
        ).status_code == 400
        assert (
            await c.post(
                "/api/v1/task_approvals/create.php",
                json={"task_id": 4, "approval_scope": "internal"},
            )
        ).status_code == 400
        complete = await c.post("/api/v1/tasks/complete.php", json={"task_id": 4})
        assert complete.json()["success"] == "True"
        closed = await c.post("/api/v1/tasks/complete.php", json={"task_id": 5})
        assert closed.status_code == 400 and closed.json()["message"] == "Ticket TKT-2 is closed."
    unresolved = FakeITFlow()
    row = unresolved.seed_ticket(ticket_id=1, ticket_client_id=0)
    unresolved.human_close_ticket_unresolved(1)
    assert row["ticket_closed_at"] and row["ticket_closed_by"] == 1
    assert row["ticket_resolved_at"] is None


@pytest.mark.anyio
async def test_round_three_task_order_ids_fault_multiplicity_and_query_key_refusal():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=3, ticket_client_id=0)
    f.seed_task(task_id=7, task_ticket_id=3, task_name="B", task_order=2)
    f.seed_task(task_id=8, task_ticket_id=3, task_name="A", task_order=1)
    async with api(f) as c:
        created = await c.post(
            "/api/v1/tasks/create.php", json={"ticket_id": 3, "task_name": "Last"}
        )
        assert created.json()["success"] == "True"
        assert f.rows["tasks"][-1]["task_order"] == 3
        await c.post("/api/v1/tasks/update.php", json={"task_id": 8, "task_order": -1})
        rows = (await c.get("/api/v1/tasks/read.php", params={"ticket_id": 3, "limit": 0})).json()[
            "data"
        ]
        assert rows[0]["task_order"] == "-1"
        assert len(rows) == 3
        assert (
            await c.get("/api/v1/clients/read.php", params={"api_key": f.api_key})
        ).status_code == 401
        assert f.requests[-1]["params"]["api_key"] == "[REDACTED]"
        f.inject_fault(ReadEndpoint.CLIENTS, "5xx", nth=2, times=2)
        assert (await c.get("/api/v1/clients/read.php")).status_code == 200
        assert (await c.get("/api/v1/clients/read.php")).status_code == 503
        assert (await c.get("/api/v1/clients/read.php")).status_code == 503
        assert (await c.get("/api/v1/clients/read.php")).status_code == 200


@pytest.mark.anyio
async def test_round_three_read_limit_is_at_least_one():
    f = FakeITFlow()
    for client_id in range(1, 4):
        f.seed("clients", client_id=client_id, client_name=f"Fixture {client_id}")
    async with api(f) as c:
        page = await c.get("/api/v1/clients/read.php", params={"limit": 0})
        assert len(page.json()["data"]) == 1


@pytest.mark.anyio
async def test_round_three_templates_use_real_project_template_ids_and_create_tasks():
    f = FakeITFlow()
    f.seed("clients", client_id=4, client_name="Fictional")
    f.seed("contacts", contact_id=5, contact_client_id=4)
    f.seed_project_template(30)
    f.project_templates[30] = [
        {
            "name": "Fallback subject",
            "details": "<b>Work</b>",
            "priority": "High",
            "agent": 2,
            "tasks": [{"name": "Subtask", "order": 2}, {"name": "First", "order": 1}],
        }
    ]
    async with api(f) as c:
        result = await c.post(
            "/api/v1/projects/create.php",
            json={
                "project_name": "Templated",
                "client_id": 4,
                "project_contact_id": 5,
                "project_manager": 1,
                "project_template_id": 30,
                "assign_to_manager": 1,
            },
        )
        assert result.status_code == 200 and result.json()["tickets_raised"] == 1
        assert f.rows["tickets"][-1]["ticket_subject"] == "Fallback subject"
        assert f.rows["tickets"][-1]["ticket_assigned_to"] == 1
        assert [t["task_order"] for t in f.rows["tasks"]] == [1, 2]
        assert f.rows["tickets"][-1]["ticket_contact_id"] == 5
        assert f.project_templates.keys().isdisjoint(f.ticket_templates)


@pytest.mark.anyio
async def test_round_three_document_content_modes_versions_and_real_read_columns():
    f = FakeITFlow()
    doc = f.seed(
        "documents",
        document_id=4,
        document_client_id=0,
        document_name="Document",
        document_content="old html",
        document_markdown="old markdown",
    )
    async with api(f) as c:
        null_content = await c.post(
            "/api/v1/documents/update.php",
            json={"document_id": 4, "client_id": 0, "document_content": None},
        )
        assert null_content.json()["success"] == "True"
        assert doc["document_content"] == "old html"
        markdown = await c.post(
            "/api/v1/documents/update.php",
            json={"document_id": 4, "client_id": 0, "document_markdown": "new\nline"},
        )
        assert markdown.json()["success"] == "True"
        assert doc["document_content"] == "<p>new<br>line</p>"
        assert doc["document_markdown"] == "new\nline"
        plain = await c.post(
            "/api/v1/documents/update.php", json={"document_id": 4, "client_id": 0}
        )
        assert plain.json()["success"] == "True"
        assert len(doc["document_versions"]) == 3
        row = (await c.get("/api/v1/documents/read.php", params={"document_id": 4})).json()["data"][
            0
        ]
        assert "document_versions" not in row


@pytest.mark.anyio
async def test_round_three_injected_clock_reference_numbers_and_persistent_fault():
    from datetime import UTC, datetime

    fixed = datetime(2025, 3, 4, 5, 6, 7, tzinfo=UTC)
    f = FakeITFlow(clock=lambda: fixed)
    async with api(f) as c:
        project = await c.post("/api/v1/projects/create.php", json={"project_name": "Clock"})
        assert project.json()["project_reference"] == "PRJ-1"
        ticket = await c.post("/api/v1/tickets/create.php", json={"ticket_subject": "Clock"})
        assert ticket.json()["ticket_reference"] == "TKT-1"
        assert f.rows["projects"][0]["project_created_at"] == "2025-03-04 05:06:07"
        assert f.rows["tickets"][0]["ticket_created_at"] == "2025-03-04 05:06:07"
        f.inject_fault(ReadEndpoint.CLIENTS, "404", persistent=True)
        assert (await c.get("/api/v1/clients/read.php")).status_code == 404
        assert (await c.get("/api/v1/clients/read.php")).status_code == 404


@pytest.mark.anyio
async def test_round_three_known_unmodelled_fields_raise_with_their_names():
    f = FakeITFlow()
    async with api(f) as c:
        with pytest.raises(RuntimeError, match="ticket_asset_id"):
            await c.post(
                "/api/v1/tickets/create.php",
                json={"ticket_subject": "Asset", "ticket_asset_id": 3},
            )
        with pytest.raises(RuntimeError, match="document_folder_id"):
            await c.post(
                "/api/v1/documents/create.php",
                json={"document_name": "Folder", "document_content": "x", "document_folder_id": 2},
            )
        with pytest.raises(RuntimeError, match="ticket_invoice_id"):
            await c.post(
                "/api/v1/tickets/create.php",
                json={"ticket_subject": "Invoice", "ticket_invoice_id": 4},
            )


@pytest.mark.anyio
async def test_round_four_create_without_document_content_uses_php_failure_text():
    f = FakeITFlow()
    async with api(f) as c:
        response = await c.post("/api/v1/documents/create.php", json={"document_name": "Empty"})
        assert response.status_code == 200
        assert response.json() == {"success": "False", "message": CREATE_FAILURE}


@pytest.mark.anyio
async def test_round_four_write_clock_ticks_by_second_and_seed_helpers_are_convenient():
    f = FakeITFlow()
    client = f.seed_client(name="Imaginary Client")
    contact = f.seed_contact(client["client_id"], name="Imaginary Contact")
    agent = f.seed_agent(name="Imaginary Agent")
    ticket = f.seed_ticket(ticket_client_id=client["client_id"])
    task = f.seed_task(task_ticket_id=ticket["ticket_id"])
    approval = f.seed_approval(task["task_id"])
    reply = f.seed_reply(ticket["ticket_id"], ticket_reply_type="Internal")
    document = f.seed_document(document_name="Fixture", document_client_id=client["client_id"])
    template_ticket = {
        "subject": "Seeded template",
        "details": "Work",
        "priority": "High",
        "agent": agent["user_id"],
        "tasks": [{"name": "Seeded task", "order": 1}],
    }
    f.seed_project_template(42, [template_ticket])
    assert contact["contact_client_id"] == client["client_id"]
    assert agent["user_id"] in f.active_users
    assert approval["approval_status"] == "pending"
    assert reply["ticket_reply_ticket_id"] == ticket["ticket_id"]
    assert document["document_id"] > 0
    assert f.project_templates[42] == [template_ticket]
    before = ticket["ticket_updated_at"]
    async with api(f) as c:
        await c.post(
            "/api/v1/tickets/update.php",
            json={
                "ticket_id": ticket["ticket_id"],
                "client_id": client["client_id"],
                "ticket_subject": "Changed",
            },
        )
    assert ticket["ticket_updated_at"] != before
    assert ticket["ticket_updated_at"] == "2026-12-10 00:00:01"


@pytest.mark.anyio
async def test_round_four_request_log_records_status_and_fault_and_retry_after_is_configurable():
    f = FakeITFlow()
    async with api(f) as c:
        ordinary = await c.get("/api/v1/clients/read.php")
        assert ordinary.status_code == 200
        f.inject_fault(ReadEndpoint.CLIENTS, "429", retry_after=7)
        response = await c.get("/api/v1/clients/read.php")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "7"
    assert f.requests[-1]["response_status"] == 429
    assert f.requests[-1]["fault"] == "429"
    assert f.requests[-2]["response_status"] == 200
    assert f.requests[-2]["fault"] is None


@pytest.mark.anyio
async def test_round_four_no_customer_helper_catches_contactless_public_reply():
    f = FakeITFlow()
    ticket = f.seed_ticket(ticket_id=1, ticket_client_id=7, ticket_contact_id=0)
    f.assert_no_customer_contact()
    async with api(f) as c:
        await c.post(
            "/api/v1/ticket_replies/create.php",
            json={
                "ticket_id": ticket["ticket_id"],
                "client_id": 7,
                "ticket_reply": "Visible",
                "ticket_reply_type": "Public",
            },
        )
    assert not f.customer_events
    with pytest.raises(AssertionError, match="public_replies"):
        f.assert_no_customer_contact()


@pytest.mark.anyio
async def test_project_budget_hours_follow_project_budget_hours_php():
    """functions/project.php:268-274: comma, two decimals, cap, zero or less stored as NULL."""
    f = FakeITFlow()
    f.seed_client(7)
    async with api(f) as c:

        async def stored(value):
            created = await c.post(
                "/api/v1/projects/create.php",
                json={"project_name": "P", "client_id": 7, "project_budget_hours": value},
            )
            assert created.json()["success"] == "True", created.text
            return f.rows["projects"][-1]["project_budget_hours"]

        assert await stored("12,345") == 12.35
        assert await stored(40) == 40.0
        assert await stored("0.004") == 0.0  # positive, so kept, rounded to 0.00
        assert await stored("9999999") == 999999.0
        assert await stored("") is None
        assert await stored("0") is None
        for bad in ("-5", "0.00", "abc", "nan", "1e"):
            refused = await c.post(
                "/api/v1/projects/create.php",
                json={"project_name": "P", "client_id": 7, "project_budget_hours": bad},
            )
            assert refused.json()["success"] == "False", bad
            assert "project_budget_hours" in refused.json()["message"]


@pytest.mark.anyio
async def test_strip_tags_only_on_the_columns_where_php_uses_escape_sql():
    """escapeSql (strip_tags) for names, descriptions and subjects; plain
    mysqli_real_escape_string (tags kept) for ticket_details, ticket_reply, document_content."""
    f = FakeITFlow()
    f.seed_client(7)
    ticket = f.seed_ticket(ticket_id=3, ticket_client_id=7, ticket_project_id=0)
    async with api(f) as c:
        project = await c.post(
            "/api/v1/projects/create.php",
            json={"project_name": "N<b>x</b>", "client_id": 7, "project_description": "a<br>b"},
        )
        assert project.json()["success"] == "True"
        row = f.rows["projects"][-1]
        assert (row["project_name"], row["project_description"]) == ("Nx", "ab")
        updated = await c.post(
            "/api/v1/tickets/update.php",
            json={
                "ticket_id": 3,
                "client_id": 7,
                "ticket_subject": "S<i>y</i>",
                "ticket_details": "d<br>e",
            },
        )
        assert updated.json()["success"] == "True"
        assert (ticket["ticket_subject"], ticket["ticket_details"]) == ("Sy", "d<br>e<br>")
        reply = await c.post(
            "/api/v1/ticket_replies/create.php",
            json={"ticket_id": 3, "client_id": 7, "ticket_reply": "r<br>s"},
        )
        assert reply.json()["success"] == "True"
        assert f.rows["ticket_replies"][-1]["ticket_reply"] == "r<br>s"
        task = await c.post(
            "/api/v1/tasks/create.php",
            json={"ticket_id": 3, "client_id": 7, "task_name": "t<br>u"},
        )
        assert task.json()["success"] == "True"
        assert f.rows["tasks"][-1]["task_name"] == "tu"
        document = await c.post(
            "/api/v1/documents/create.php",
            json={
                "client_id": 0,
                "document_name": "n<br>m",
                "document_description": "d<br>e",
                "document_content": "<p>c</p>",
            },
        )
        assert document.json()["success"] == "True"
        stored = f.rows["documents"][-1]
        assert (stored["document_name"], stored["document_description"]) == ("nm", "de")
        assert stored["document_content"] == "<p>c</p>"


@pytest.mark.anyio
async def test_document_create_matches_php_empty_and_strip_tags_for_names():
    f = FakeITFlow()
    async with api(f) as c:
        zero = await c.post(
            "/api/v1/documents/create.php",
            json={"client_id": 0, "document_name": "0", "document_content": "body"},
        )
        assert zero.status_code == 200
        assert zero.json()["success"] == "False"
        assert f.rows["documents"] == []

        created = await c.post(
            "/api/v1/documents/create.php",
            json={
                "client_id": 0,
                "document_name": "Guide <unfinished",
                "document_description": "Comparison a < b",
                "document_content": "body",
            },
        )
        assert created.json()["success"] == "True"
        row = f.rows["documents"][0]
        assert row["document_name"] == "Guide"
        assert row["document_description"] == "Comparison a < b"


@pytest.mark.anyio
async def test_every_write_to_an_existing_row_moves_its_updated_at_column():
    """MySQL ``ON UPDATE current_timestamp()`` (db.sql): the kit's expected_updated_at checks
    rely on the fake moving the column on each write, whatever the endpoint."""
    stamp = "2026-01-01 00:00:00"
    cases = [
        ("projects/update.php", "projects", "project_updated_at", {"project_name": "New"}),
        ("tickets/update.php", "tickets", "ticket_updated_at", {"ticket_subject": "New"}),
        ("tickets/resolve.php", "tickets", "ticket_updated_at", {}),
        ("tasks/update.php", "tasks", "task_updated_at", {"task_name": "New"}),
        ("tasks/complete.php", "tasks", "task_updated_at", {}),
        ("documents/update.php", "documents", "document_updated_at", {"document_name": "New"}),
    ]
    for endpoint, table, column, fields in cases:
        fake = FakeITFlow()
        project = fake.seed_project(project_id=1, project_client_id=17)
        ticket = fake.seed_ticket(ticket_id=1, ticket_client_id=17, ticket_status=2)
        task = fake.seed_task(task_id=1, task_ticket_id=1)
        document = fake.seed_document(document_id=1, document_client_id=17)
        row = {"projects": project, "tickets": ticket, "tasks": task, "documents": document}[table]
        row[column] = stamp
        keys = {"projects": "project_id", "tickets": "ticket_id", "tasks": "task_id"}
        body = {"client_id": 17, keys.get(table, "document_id"): 1, **fields}
        async with api(fake) as c:
            answer = (await c.post("/api/v1/" + endpoint, json=body)).json()
        assert answer.get("success") in (True, "True"), (endpoint, answer)
        assert row[column] != stamp, f"{endpoint} left {column} unchanged"
