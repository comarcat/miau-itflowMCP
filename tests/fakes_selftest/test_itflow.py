"""PHP-derived behavior checks for the fake API."""

from contextlib import asynccontextmanager

import httpx
import pytest
from tests.fakes.itflow import ENDPOINTS, FakeITFlow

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
            if endpoint is ReadEndpoint.TASKS:
                assert response.status_code == 400
            else:
                assert response.json()["success"] == "False"
        for endpoint in WriteEndpoint:
            response = await c.post("/api/v1/" + endpoint.value, json={})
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
    gate = f.seed("task_approvals", approval_id=1, approval_task_id=12, approval_status="pending")
    f.seed_task(task_id=13, task_ticket_id=22, ticket_client_id=0, task_name="Second")
    async with api(f) as c:
        by_ticket = (
            await c.get(
                "/api/v1/tasks/read.php", params={"ticket_id": "22tail", "limit": 1, "offset": 1}
            )
        ).json()
        assert {item["task_id"] for item in by_ticket["data"]} == {12, 13}
        row12 = next(item for item in by_ticket["data"] if item["task_id"] == 12)
        assert row12["approvals"][0]["approval_status"] == "pending"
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
        assert [r["ticket_id"] for r in rows] == [2, 3]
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
        nochange = (
            await c.post(
                "/api/v1/tickets/update.php",
                json={"ticket_id": 1, "client_id": 5, "ticket_subject": "before"},
            )
        ).json()
        assert nochange["message"] == "No rows changed"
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
async def test_human_helpers_raise_and_php_intval_and_fault_after_write_is_read_timeout():
    f = FakeITFlow()
    f.seed_ticket(ticket_id=1, ticket_client_id=0)
    with pytest.raises(KeyError):
        f.human_approve(999)
    with pytest.raises(KeyError):
        f.human_close_ticket(999)
    async with api(f) as c:
        got = (await c.get("/api/v1/tickets/read.php", params={"ticket_id": "1trailing"})).json()
        assert got["data"][0]["ticket_id"] == 1
        f.human_change_ticket("1tail", ticket_subject="Human change")
        assert f.rows["tickets"][0]["ticket_subject"] == "Human change"
        f.human_close_ticket("1suffix")
        assert f.rows["tickets"][0]["ticket_status"] == 5
        assert f.rows["tickets"][0]["ticket_closed_at"]
        f.inject_fault(WriteEndpoint.TICKETS_CREATE, "connect_timeout")
        with pytest.raises(httpx.ConnectTimeout):
            await c.post("/api/v1/tickets/create.php", json={"ticket_subject": "not applied"})
        assert not any(r.get("ticket_subject") == "not applied" for r in f.rows["tickets"])
        f.inject_fault(WriteEndpoint.TICKETS_CREATE, "read_timeout")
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
        await c.post(
            "/api/v1/tickets/create.php",
            json={
                "ticket_subject": "templated",
                "client_id": 4,
                "ticket_project_id": 1,
                "ticket_template_id": 1,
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
    _ = f.seed_project(project_id=1, project_client_id=0, project_contact_id=5)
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
        assert len(detail["tickets"]) == 3 and detail["phases"][0]["project_phase_id"] == 1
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
