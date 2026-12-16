from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sqlite3
import sys
import textwrap
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import LATEST_PROTOCOL_VERSION
from starlette.responses import JSONResponse, StreamingResponse
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.config import Settings
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.identity import HttpIdentityProvider
from miautrix_itflow_mcp.models import (
    LOCAL_WRITES,
    MUTATIONS,
    Role,
    ToolName,
    ToolResult,
    Verification,
)
from miautrix_itflow_mcp.server import create_http_app, create_server, current_identity_name

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Acceptance:
    def __init__(self, kit: ToolKit, settings: Settings, app: Any) -> None:
        self.kit = kit
        self.settings = settings
        self.app = app
        self.base_url = ""
        self.call_count = 0

    @asynccontextmanager
    async def client(self, identity: str = "orchestrator") -> AsyncIterator[Client]:
        async with (
            httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.kit.identity_tokens[identity]}"},
            ) as http,
            Client(streamable_http_client(f"{self.base_url}/mcp", http_client=http)) as client,
        ):
            yield client

    async def call(
        self, identity: str, tool: str, arguments: Mapping[str, Any] | None = None
    ) -> ToolResult:
        self.call_count += 1
        async with self.client(identity) as client:
            result = await client.call_tool(tool, dict(arguments or {}))
        assert result.structured_content is not None
        return ToolResult.model_validate(result.structured_content)


@asynccontextmanager
async def acceptance(
    tmp_path: Path,
    *,
    role: Role = Role.ORCHESTRATOR,
    scopes: dict[str, Any] | None = None,
    read_only: bool = False,
    status_map: dict[str, int] | None = None,
    approver: int | None = None,
    fake: FakeITFlow | None = None,
) -> AsyncIterator[Acceptance]:
    async with ToolKit(
        tmp_path,
        role=role,
        scopes=scopes,
        read_only=read_only,
        status_map=status_map,
        approver=approver,
        fake=fake,
    ) as kit:
        identities = tuple(
            replace(identity, project_ids=frozenset({1}))
            if identity.name == "executor" and role is Role.ORCHESTRATOR
            else identity
            for identity in kit.settings.identities
        )
        settings = replace(kit.settings, identities=identities, transport="http")
        kit.app.policy._settings = settings
        # The inner runner, not the C15Runner wrapper: assigning on the wrapper would
        # just create an attribute nobody reads, leaving the real runner on the stdio
        # provider, so every token would execute as the fixture's fixed identity. In
        # production the provider is passed to OperationRunner's constructor.
        kit.operation_runner.identities = HttpIdentityProvider(settings, current_identity_name)
        mcp = create_server(kit.app)
        http_app = create_http_app(mcp, settings)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        sock.setblocking(False)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(http_app, log_level="critical"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            assert server.started
            acceptance_app = Acceptance(kit, settings, http_app)
            acceptance_app.base_url = f"http://127.0.0.1:{port}"
            yield acceptance_app
        finally:
            server.should_exit = True
            await task


@pytest.mark.anyio
async def test_A01_http_bearer_discovery_and_scoped_read(tmp_path: Path) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        project = app.kit.fake.seed_project(project_client_id=0, project_name="Synthetic A01")
        assert project["project_id"] == 1
        async with app.client("reader") as client:
            listed = await client.list_tools()
            assert {tool.name for tool in listed.tools} == {
                "itflow_health",
                "list_clients",
                "list_projects",
                "get_project",
                "list_project_tickets",
                "get_project_status",
                "get_project_wbs",
                "create_project",
                "update_project",
                "apply_project_template",
                "archive_project",
                "unarchive_project",
                "get_ticket",
                "create_work_package",
                "update_work_package",
                "resolve_work_package",
                "list_tasks",
                "get_approval_status",
                "create_task",
                "update_task",
                "complete_task",
                "add_internal_note",
                "log_work",
                "report_blocker",
                "request_approval",
                "list_documents",
                "create_document",
                "update_document",
                "prepare_project_closure",
                "list_credentials",
                "create_credential",
                "update_credential",
                "request_credential_metadata_access",
                "list_contacts",
                "list_assets",
                "list_software",
                "list_kb_articles",
                "create_kb_article",
                "update_kb_article",
                "archive_kb_article",
                "unarchive_kb_article",
                "send_public_reply",
                "list_categories",
                "claim_work_package",
                "release_work_package",
                "handover_work_package",
                "list_work_claims",
            }
            result = await client.call_tool("get_project", {"project_id": 1})
            assert result.structured_content["ok"] is True
            assert "ticket_url_key" not in str(result.structured_content)


@pytest.mark.anyio
async def test_A02_internal_project_end_to_end_story_covers_A02_to_A09(
    tmp_path: Path, caplog: Any
) -> None:
    async with acceptance(
        tmp_path,
        scopes={"client_ids": [0], "project_ids": [1], "ticket_ids": []},
        approver=1,
        status_map={"blocked": 3},
    ) as app:
        caplog.set_level(logging.DEBUG, logger="miautrix_itflow_mcp")
        project_result = await app.call(
            "orchestrator",
            "create_project",
            {
                "project_name": "Acceptance internal project",
                "client_id": 0,
                "start": "2026-12-01",
                "due": "2026-12-31",
                "operation_id": "acceptance-project-create-001",
            },
        )
        assert project_result.ok and project_result.verification is Verification.VERIFIED
        project_id = project_result.entity_id
        assert project_id == 1
        assert app.kit.fake.rows["projects"][0]["project_client_id"] == 0
        hidden_project = app.kit.fake.seed_project(project_id=2, project_client_id=0)
        outside_worker_scope = await app.call("executor", "get_project", {"project_id": 2})
        assert hidden_project["project_id"] == 2
        assert outside_worker_scope.error
        assert outside_worker_scope.error.code is ErrorCode.NOT_FOUND

        packages: list[int] = []
        tasks: list[int] = []
        for index, subject in enumerate(("Discovery", "Delivery"), start=1):
            package = await app.call(
                "orchestrator",
                "create_work_package",
                {
                    "project_id": project_id,
                    "subject": subject,
                    "details": f"Acceptance work package {index}",
                    "operation_id": f"acceptance-package-create-00{index}",
                },
            )
            assert package.ok
            packages.append(package.entity_id or 0)
            for order, name in enumerate(("Prepare", "Review"), start=1):
                task = await app.call(
                    "orchestrator",
                    "create_task",
                    {
                        "ticket_id": package.entity_id,
                        "name": f"{subject} {name}",
                        "estimate_minutes": 30 * order,
                        "operation_id": f"acceptance-task-{index}-{order}-001",
                    },
                )
                assert task.ok
                tasks.append(task.entity_id or 0)

        dates = await app.call(
            "orchestrator",
            "update_project",
            {
                "project_id": project_id,
                "start": "2026-12-02",
                "due": "2027-01-15",
                "operation_id": "acceptance-project-dates-001",
            },
        )
        assert dates.ok and dates.verification is Verification.VERIFIED
        project_row = app.kit.fake.rows["projects"][0]
        assert project_row["project_start"] == "2026-12-02"
        assert project_row["project_due"] == "2027-01-15"

        task_rows = sorted(
            (row for row in app.kit.fake.rows["tasks"] if row["task_ticket_id"] == packages[0]),
            key=lambda row: row["task_order"],
        )
        assert [row["task_name"] for row in task_rows] == ["Discovery Prepare", "Discovery Review"]
        assert [row["task_order"] for row in task_rows] == [1, 2]

        worker_args = {"ticket_id": packages[0]}
        note = await app.call(
            "executor",
            "add_internal_note",
            {
                **worker_args,
                "text": "Reviewed internal scope",
                "operation_id": "acceptance-note-001",
            },
        )
        hours = await app.call(
            "executor",
            "log_work",
            {
                **worker_args,
                "summary": "Completed acceptance review",
                "duration": "00:30:00",
                "operation_id": "acceptance-hours-001",
            },
        )
        blocker = await app.call(
            "executor",
            "report_blocker",
            {
                **worker_args,
                "cause": "Waiting for owner review",
                "impact": "Delivery cannot finish",
                "next_action": "Owner approves the gate",
                "operation_id": "acceptance-blocker-001",
            },
        )
        assert note.ok and hours.ok and blocker.ok
        assert app.kit.fake.rows["tickets"][0]["ticket_status"] == 3

        approval = await app.call(
            "executor",
            "request_approval",
            {"task_id": tasks[0], "operation_id": "acceptance-gate-001"},
        )
        assert approval.ok
        blocked = await app.call(
            "executor",
            "complete_task",
            {
                "task_id": tasks[0],
                "evidence": "Acceptance evidence",
                "operation_id": "acceptance-complete-001",
            },
        )
        assert blocked.error and blocked.error.code is ErrorCode.PRECONDITION_FAILED
        assert not app.kit.fake.rows["tasks"][0].get("task_completed_at")
        app.kit.fake.human_approve(approval.entity_id)
        completed = await app.call(
            "executor",
            "complete_task",
            {
                "task_id": tasks[0],
                "evidence": "Acceptance evidence",
                "operation_id": "acceptance-complete-001",
            },
        )
        assert completed.ok

        document = await app.call(
            "orchestrator",
            "create_document",
            {
                "name": "Acceptance handoff",
                "markdown": "Internal handoff document",
                "client_id": 0,
                "operation_id": "acceptance-document-001",
            },
        )
        assert document.ok
        linked_note = await app.call(
            "executor",
            "add_internal_note",
            {
                **worker_args,
                "text": f"Internal handoff document ID {document.entity_id}",
                "operation_id": "acceptance-document-note-001",
            },
        )
        assert linked_note.ok
        assert app.kit.fake.rows["documents"][0]["document_client_id"] == 0
        assert "document_client_visible" not in document.data
        assert len(app.kit.fake.rows["ticket_replies"]) >= 4
        assert all(
            row["ticket_reply_type"] == "Internal" for row in app.kit.fake.rows["ticket_replies"]
        )
        assert app.kit.fake.rows["ticket_replies"][1]["ticket_reply_time_worked"] == "00:30:00"
        assert "Waiting for owner review" in app.kit.fake.rows["ticket_replies"][2]["ticket_reply"]
        assert str(document.entity_id) in app.kit.fake.rows["ticket_replies"][-1]["ticket_reply"]

        progress = await app.call("executor", "get_project_status", {"project_id": project_id})
        assert progress.ok
        assert progress.data["tickets"]["total"] == len(
            [row for row in app.kit.fake.rows["tickets"] if row["ticket_project_id"] == project_id]
        )
        assert progress.data["tasks"]["total"] == len(
            [row for row in app.kit.fake.rows["tasks"] if row["task_ticket_id"] in packages]
        )

        story_texts = (
            "Acceptance internal project",
            "Acceptance work package 1",
            "Acceptance work package 2",
            "Discovery Prepare",
            "Discovery Review",
            "Delivery Prepare",
            "Delivery Review",
            "Reviewed internal scope",
            "Completed acceptance review",
            "Waiting for owner review",
            "Delivery cannot finish",
            "Owner approves the gate",
            "Acceptance evidence",
            "Acceptance handoff",
            "Internal handoff document",
            f"Internal handoff document ID {document.entity_id}",
        )
        secrets = (*app.kit.identity_tokens.values(), app.kit.fake.api_key)
        assert all(value not in caplog.text for value in (*story_texts, *secrets))
        connection = app.kit._database._db()
        audit_rows = connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        assert audit_rows == app.call_count
        audit_dump = str(connection.execute("SELECT * FROM audit").fetchall())
        assert all(value not in audit_dump for value in (*story_texts, *secrets))
        connection.commit()
        with sqlite3.connect(app.kit.db_path) as stored:
            operation_rows = stored.execute("SELECT * FROM operations").fetchall()
            step_rows = stored.execute("SELECT * FROM operation_steps").fetchall()
        serialized_steps = " ".join(str(row) for row in step_rows)
        serialized_operations = " ".join(str(row) for row in operation_rows)
        serialized_sqlite = serialized_operations + " " + serialized_steps
        assert all(value not in serialized_sqlite for value in secrets)
        # Operation result caches retain entity data needed to replay successful answers.
        retained_story_texts = [
            "Acceptance internal project",
            "Acceptance work package 1",
            "Acceptance work package 2",
            "Discovery Prepare",
            "Discovery Review",
            "Delivery Prepare",
            "Delivery Review",
            "Reviewed internal scope",
            "Completed acceptance review",
            "Waiting for owner review",
            "Delivery cannot finish",
            "Owner approves the gate",
            "Acceptance handoff",
            "Internal handoff document",
            f"Internal handoff document ID {document.entity_id}",
        ]
        assert [value for value in story_texts if value in serialized_operations] == (
            retained_story_texts
        )
        assert [value for value in story_texts if value in serialized_steps] == retained_story_texts
        assert "Acceptance evidence" not in serialized_sqlite
        assert all(value not in caplog.text for value in story_texts)


@pytest.mark.anyio
async def test_A10_repeat_and_payload_mismatch_across_mutation_tools(tmp_path: Path) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        project_args = {
            "project_name": "Idempotent project",
            "client_id": 0,
            "operation_id": "acceptance-idempotent-project-001",
        }
        project = await app.call("orchestrator", "create_project", project_args)
        repeated = await app.call("orchestrator", "create_project", project_args)
        mismatch = await app.call(
            "orchestrator", "create_project", {**project_args, "project_name": "Changed name"}
        )
        assert project.ok and repeated == project
        assert mismatch.error and mismatch.error.code is ErrorCode.OPERATION_MISMATCH
        ticket = await app.call(
            "orchestrator",
            "create_work_package",
            {
                "project_id": project.entity_id,
                "subject": "Idempotent work",
                "details": "Work package",
                "operation_id": "acceptance-idempotent-ticket-001",
            },
        )
        note_args = {
            "ticket_id": ticket.entity_id,
            "text": "A single internal note",
            "operation_id": "acceptance-idempotent-note-001",
        }
        note = await app.call("executor", "add_internal_note", note_args)
        note_again = await app.call("executor", "add_internal_note", note_args)
        doc_args = {
            "name": "Idempotent document",
            "markdown": "Document body",
            "client_id": 0,
            "operation_id": "acceptance-idempotent-doc-001",
        }
        document = await app.call("orchestrator", "create_document", doc_args)
        document_again = await app.call("orchestrator", "create_document", doc_args)
        assert note.ok and note_again == note and document.ok and document_again == document
        assert len(app.kit.fake.rows["projects"]) == 1
        assert len(app.kit.fake.rows["tickets"]) == 1
        assert len(app.kit.fake.rows["ticket_replies"]) == 1
        assert len(app.kit.fake.rows["documents"]) == 1
        task = app.kit.fake.seed_task(
            task_id=44, task_ticket_id=ticket.entity_id, ticket_client_id=0
        )
        complete_args = {
            "task_id": task["task_id"],
            "evidence": "Acceptance completion evidence",
            "operation_id": "acceptance-idempotent-complete-001",
        }
        completed = await app.call("executor", "complete_task", complete_args)
        completed_again = await app.call("executor", "complete_task", complete_args)
        changed_completion = await app.call(
            "executor", "complete_task", {**complete_args, "evidence": "Changed evidence"}
        )
        assert completed.ok and completed_again == completed
        assert changed_completion.error
        assert changed_completion.error.code is ErrorCode.OPERATION_MISMATCH
        assert (
            len([row for row in app.kit.fake.rows["tasks"] if row["task_id"] == task["task_id"]])
            == 1
        )
        assert (
            len(
                [
                    row
                    for row in app.kit.fake.rows["ticket_replies"]
                    if "Acceptance completion evidence" in row.get("ticket_reply", "")
                ]
            )
            == 1
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "scope", "table", "foreign_scope", "path"),
    [
        (
            "create_project",
            {
                "project_name": "Private project",
                "client_id": 17,
                "operation_id": "replay-project-privacy-001",
            },
            {"client_ids": [17], "project_ids": [1]},
            "projects",
            {"project_client_id": 18},
            "stored",
        ),
        (
            "create_document",
            {
                "name": "Private document",
                "markdown": "Private body",
                "client_id": 0,
                "operation_id": "replay-document-privacy-001",
            },
            {"client_ids": [0], "project_ids": [1]},
            "documents",
            {"document_client_id": 18},
            "stored",
        ),
        (
            "create_project",
            {
                "project_name": "Private project",
                "client_id": 17,
                "operation_id": "reconcile-project-privacy-001",
            },
            {"client_ids": [17], "project_ids": [1]},
            "projects",
            {"project_client_id": 18},
            "reconcile",
        ),
        (
            "create_document",
            {
                "name": "Private document",
                "markdown": "Private body",
                "client_id": 0,
                "operation_id": "reconcile-document-privacy-001",
            },
            {"client_ids": [0], "project_ids": [1]},
            "documents",
            {"document_client_id": 18},
            "reconcile",
        ),
    ],
)
async def test_registered_mutation_replay_does_not_disclose_foreign_stored_entity(
    tmp_path: Path,
    tool: str,
    arguments: dict[str, Any],
    scope: dict[str, Any],
    table: str,
    foreign_scope: dict[str, int],
    path: str,
) -> None:
    fake = FakeITFlow()
    if tool == "create_project":
        fake.seed_client(17, name="Tenant 17")
    async with acceptance(tmp_path, scopes=scope, fake=fake) as app:
        created = await app.call("orchestrator", tool, arguments)
        assert created.ok and created.entity_id is not None
        assert app.kit._database is not None
        database = app.kit._database
        step = await database.last_step_result("orchestrator", arguments["operation_id"])
        assert step is not None and step["data"] is not None
        stored = {**step["data"], **foreign_scope}
        if path == "reconcile":
            await database.set_step(
                "orchestrator",
                arguments["operation_id"],
                step["step_name"],
                "written",
                created.entity_id,
                stored,
            )
            scope_field = (
                "project_description" if tool == "create_project" else "document_description"
            )
            next(
                row
                for row in app.kit.fake.rows[table]
                if row["project_id" if tool == "create_project" else "document_id"]
                == created.entity_id
            )[scope_field] = ""
        else:
            await asyncio.to_thread(
                database._connection.execute,
                "UPDATE operation_steps SET result_json=? "
                "WHERE identity=? AND operation_id=? AND step_name=?",
                (
                    json.dumps(stored),
                    "orchestrator",
                    arguments["operation_id"],
                    step["step_name"],
                ),
            )
        await database.set_status("orchestrator", arguments["operation_id"], "unknown")
        before = len(app.kit.fake.rows[table])
        replay = await app.call("orchestrator", tool, arguments)
        assert not replay.ok and replay.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert replay.entity_id is None
        assert str(created.entity_id) not in replay.error.message
        assert len(app.kit.fake.rows[table]) == before == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "arguments", "initial_scope", "table"),
    [
        (
            "create_project",
            {
                "project_name": "Tenant project",
                "client_id": 17,
                "operation_id": "cross-tenant-project-replay-001",
            },
            {"client_ids": [17], "project_ids": [1]},
            "projects",
        ),
        (
            "create_document",
            {
                "name": "Internal document",
                "markdown": "Internal body",
                "client_id": 0,
                "operation_id": "cross-tenant-document-replay-001",
            },
            {"client_ids": [0], "project_ids": [1]},
            "documents",
        ),
    ],
)
async def test_registered_cross_client_replay_is_refused_without_data(
    tmp_path: Path,
    tool: str,
    arguments: dict[str, Any],
    initial_scope: dict[str, Any],
    table: str,
) -> None:
    fake = FakeITFlow()
    if tool == "create_project":
        fake.seed_client(17, name="Tenant 17")
    async with acceptance(tmp_path, scopes=initial_scope, fake=fake) as app:
        first = await app.call("orchestrator", tool, arguments)
        assert first.ok and first.entity_id is not None
        replay_settings = replace(
            app.settings,
            identities=tuple(
                replace(identity, client_ids=frozenset({18}))
                if identity.name == "owner"
                else identity
                for identity in app.settings.identities
            ),
        )
        app.kit.app.policy._settings = replay_settings
        app.kit.operation_runner.identities = HttpIdentityProvider(
            replay_settings, current_identity_name
        )
        before = len(app.kit.fake.rows[table])
        replay = await app.call("owner", tool, arguments)
        assert not replay.ok and replay.error.code is ErrorCode.NOT_FOUND
        assert replay.entity_id is None and replay.data is None
        assert str(first.entity_id) not in replay.error.message
        assert len(app.kit.fake.rows[table]) == before == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "endpoint", [WriteEndpoint.TICKET_REPLIES_CREATE, WriteEndpoint.TASKS_COMPLETE]
)
async def test_A11_lost_write_answer_reconciles_without_reposting(
    tmp_path: Path, endpoint: WriteEndpoint
) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        project = await app.call(
            "orchestrator",
            "create_project",
            {
                "project_name": "Lost answer project",
                "client_id": 0,
                "operation_id": "acceptance-lost-project-001",
            },
        )
        app.kit.fake.seed_ticket(
            ticket_id=45, ticket_client_id=0, ticket_project_id=project.entity_id
        )
        task = app.kit.fake.seed_task(task_id=45, task_ticket_id=45, ticket_client_id=0)
        args = {
            "task_id": task["task_id"],
            "evidence": "Lost completion answer",
            "operation_id": f"acceptance-lost-completion-{endpoint.name.lower()}-001",
        }
        app.kit.fake.inject_fault(endpoint, "drop", after=True)
        first = await app.call("executor", "complete_task", args)
        assert first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
        recovered = await app.call("executor", "complete_task", args)
        assert recovered.ok
        assert len([row for row in app.kit.fake.rows["tasks"] if row["task_id"] == 45]) == 1
        assert app.kit.fake.rows["tasks"][-1].get("task_completed_at")
        assert (
            len(
                [
                    row
                    for row in app.kit.fake.rows["ticket_replies"]
                    if "Lost completion answer" in row.get("ticket_reply", "")
                ]
            )
            == 1
        )
        for sent_endpoint in (
            WriteEndpoint.TICKET_REPLIES_CREATE,
            WriteEndpoint.TASKS_COMPLETE,
        ):
            assert sum(request["path"] == sent_endpoint for request in app.kit.fake.requests) == 1


@pytest.mark.anyio
async def test_A17_concurrent_same_operation_is_applied_once(tmp_path: Path) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        project = await app.call(
            "orchestrator",
            "create_project",
            {
                "project_name": "Concurrent project",
                "client_id": 0,
                "operation_id": "acceptance-concurrent-project-001",
            },
        )
        args = {
            "project_id": project.entity_id,
            "subject": "Concurrent package",
            "details": "Same operation payload",
            "operation_id": "acceptance-concurrent-ticket-001",
        }
        results = await asyncio.gather(
            app.call("orchestrator", "create_work_package", args),
            app.call("orchestrator", "create_work_package", args),
        )
        assert sum(result.ok for result in results) >= 1
        assert all(
            result.ok
            or (result.error is not None and result.error.code is ErrorCode.OPERATION_IN_PROGRESS)
            for result in results
        )
        assert len(app.kit.fake.rows["tickets"]) == 1
        assert (
            sum(
                request["method"] == "POST" and request["path"] == WriteEndpoint.TICKETS_CREATE
                for request in app.kit.fake.requests
            )
            == 1
        )


@pytest.mark.anyio
async def test_A14_closure_changes_from_blocked_to_ready_after_work_finishes(
    tmp_path: Path,
) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        project = app.kit.fake.seed_project(project_id=1, project_client_id=0)
        ticket = app.kit.fake.seed_ticket(
            ticket_id=1,
            ticket_client_id=0,
            ticket_project_id=project["project_id"],
            ticket_contact_id=0,
        )
        task = app.kit.fake.seed_task(
            task_id=1, task_ticket_id=ticket["ticket_id"], ticket_client_id=0
        )
        pending = await app.call("reader", "prepare_project_closure", {"project_id": 1})
        assert pending.ok and pending.data["ready"] is False
        assert any(item["kind"] == "open_task" for item in pending.data["missing"])
        completed = await app.call(
            "executor",
            "complete_task",
            {
                "task_id": task["task_id"],
                "evidence": "Finished",
                "operation_id": "acceptance-close-task-001",
            },
        )
        assert completed.ok
        resolved = await app.call(
            "orchestrator",
            "resolve_work_package",
            {"ticket_id": ticket["ticket_id"], "operation_id": "acceptance-close-ticket-001"},
        )
        assert resolved.ok
        ready = await app.call("reader", "prepare_project_closure", {"project_id": 1})
        assert ready.ok and ready.data["ready"] is True


@pytest.mark.anyio
async def test_A16_sdk_and_raw_json_rpc_work_for_each_role(tmp_path: Path) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        for role in ("reader", "executor", "orchestrator", "owner"):
            async with app.client(role) as client:
                listed = await client.list_tools()
                assert "itflow_health" in {tool.name for tool in listed.tools}
                result = await client.call_tool("itflow_health", {})
                assert result.structured_content["ok"] is True
            async with httpx.AsyncClient(base_url=app.base_url) as raw:
                response = await raw.post(
                    "/mcp",
                    headers={
                        "Authorization": f"Bearer {app.kit.identity_tokens[role]}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": role,
                        "method": "tools/call",
                        "params": {"name": "itflow_health", "arguments": {}},
                    },
                )
                assert response.status_code == 200
                payload = json.loads(
                    next(
                        line.removeprefix("data: ")
                        for line in response.text.splitlines()
                        if line.startswith("data: ")
                    )
                )
                assert payload["result"]["structuredContent"]["ok"] is True


@pytest.mark.anyio
async def test_A18_privacy_notifications_and_audit_redaction(tmp_path: Path, caplog: Any) -> None:
    marker = "FOREIGN_CLIENT_PRIVATE_MARKER"
    evidence = "PRIVATE_ACCEPTANCE_EVIDENCE_TEXT"
    async with acceptance(
        tmp_path, scopes={"client_ids": [0, 18], "project_ids": [1]}, approver=2
    ) as app:
        project = app.kit.fake.seed_project(project_id=1, project_client_id=0)
        visible_ticket = app.kit.fake.seed_ticket(
            ticket_id=1, ticket_client_id=0, ticket_project_id=project["project_id"]
        )
        app.kit.fake.seed_ticket(
            ticket_id=801,
            ticket_client_id=18,
            ticket_project_id=project["project_id"],
            ticket_subject=marker,
            ticket_reference="FOREIGN-801",
            ticket_url_key="FOREIGN_ACCESS_KEY_MARKER",
        )
        caplog.set_level(logging.DEBUG, logger="miautrix_itflow_mcp")
        note = await app.call(
            "executor",
            "add_internal_note",
            {
                "ticket_id": visible_ticket["ticket_id"],
                "text": evidence,
                "operation_id": "acceptance-audit-note-001",
            },
        )
        visible = await app.call("executor", "get_project_status", {"project_id": 1})
        assert note.ok and visible.ok
        assert marker not in str(visible.model_dump())
        assert "FOREIGN_ACCESS_KEY_MARKER" not in str(visible.model_dump())
        app.kit.fake.assert_no_customer_contact()
        assert app.kit.fake.api_key not in caplog.text
        bearer = app.kit.identity_tokens["executor"]
        assert bearer not in caplog.text
        assert evidence not in caplog.text
        assert marker not in caplog.text
        assert "FOREIGN_ACCESS_KEY_MARKER" not in caplog.text
        connection = app.kit._database._db()
        audit_rows = connection.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        assert audit_rows == 2
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM audit WHERE tool = 'add_internal_note'"
            ).fetchone()[0]
            == 1
        )
        app.kit._database._db().commit()
        db_bytes = app.kit.db_path.read_bytes()
        assert evidence.encode() not in db_bytes
        assert app.kit.fake.api_key.encode() not in db_bytes
        assert bearer.encode() not in db_bytes
        assert marker.encode() not in db_bytes
        assert b"FOREIGN_ACCESS_KEY_MARKER" not in db_bytes


@pytest.mark.anyio
async def test_A12_all_published_tools_reject_unauthenticated_and_unauthorized_use(
    tmp_path: Path,
) -> None:
    async with acceptance(
        tmp_path,
        scopes={"client_ids": [0], "project_ids": [1], "ticket_ids": [1]},
        approver=2,
    ) as app:
        project = app.kit.fake.seed_project(project_id=1, project_client_id=0)
        ticket = app.kit.fake.seed_ticket(
            ticket_id=1, ticket_client_id=0, ticket_project_id=project["project_id"]
        )
        app.kit.fake.seed_task(task_id=1, task_ticket_id=ticket["ticket_id"], ticket_client_id=0)
        app.kit.fake.seed_document(document_id=1, document_client_id=0)
        args_by_tool: dict[str, dict[str, Any]] = {
            "itflow_health": {},
            "list_clients": {},
            "list_projects": {"client_id": 0},
            "get_project": {"project_id": 1},
            "list_project_tickets": {"project_id": 1},
            "get_project_status": {"project_id": 1},
            "get_project_wbs": {"project_id": 1},
            "create_project": {
                "project_name": "Denied project",
                "client_id": 0,
                "operation_id": "acceptance-denied-project-001",
            },
            "update_project": {
                "project_id": 1,
                "project_name": "Denied rename",
                "operation_id": "acceptance-denied-project-update-001",
            },
            "archive_project": {
                "project_id": 1,
                "operation_id": "acceptance-denied-archive-001",
            },
            "unarchive_project": {
                "project_id": 1,
                "operation_id": "acceptance-denied-unarchive-001",
            },
            "apply_project_template": {
                "project_id": 1,
                "template_id": 101,
                "operation_id": "acceptance-denied-template-001",
            },
            "get_ticket": {"ticket_id": 1},
            "create_work_package": {
                "project_id": 1,
                "subject": "Denied package",
                "details": "Test",
                "operation_id": "acceptance-denied-package-001",
            },
            "update_work_package": {
                "ticket_id": 1,
                "subject": "Denied update",
                "operation_id": "acceptance-denied-ticket-update-001",
            },
            "resolve_work_package": {
                "ticket_id": 1,
                "operation_id": "acceptance-denied-resolve-001",
            },
            "list_tasks": {"ticket_id": 1},
            "get_approval_status": {"task_id": 1},
            "create_task": {
                "ticket_id": 1,
                "name": "Denied task",
                "operation_id": "acceptance-denied-task-create-001",
            },
            "update_task": {
                "task_id": 1,
                "name": "Denied task update",
                "operation_id": "acceptance-denied-task-update-001",
            },
            "complete_task": {
                "task_id": 1,
                "evidence": "Denied",
                "operation_id": "acceptance-denied-complete-001",
            },
            "add_internal_note": {
                "ticket_id": 1,
                "text": "Denied note",
                "operation_id": "acceptance-denied-note-001",
            },
            "log_work": {
                "ticket_id": 1,
                "summary": "Denied hours",
                "duration": "00:05:00",
                "operation_id": "acceptance-denied-hours-001",
            },
            "report_blocker": {
                "ticket_id": 1,
                "cause": "Denied",
                "impact": "Denied",
                "next_action": "Denied",
                "operation_id": "acceptance-denied-blocker-001",
            },
            "request_approval": {
                "task_id": 1,
                "operation_id": "acceptance-denied-approval-001",
            },
            "list_documents": {"client_id": 0},
            "create_document": {
                "name": "Denied document",
                "markdown": "Denied",
                "client_id": 0,
                "operation_id": "acceptance-denied-document-create-001",
            },
            "update_document": {
                "document_id": 1,
                "client_id": 0,
                "markdown": "Denied update",
                "operation_id": "acceptance-denied-document-update-001",
            },
            "prepare_project_closure": {"project_id": 1},
            "list_credentials": {},
            "list_contacts": {},
            "list_assets": {},
            "list_software": {},
            "list_kb_articles": {},
            "list_categories": {},
            "create_kb_article": {
                "kb_article_title": "Denied article",
                "kb_article_markdown": "Fake test content",
                "operation_id": "acceptance-denied-kb-create-001",
            },
            "update_kb_article": {
                "kb_article_id": 1,
                "kb_article_title": "Denied article update",
                "operation_id": "acceptance-denied-kb-update-001",
            },
            "archive_kb_article": {
                "kb_article_id": 1,
                "operation_id": "acceptance-denied-kb-archive-001",
            },
            "unarchive_kb_article": {
                "kb_article_id": 1,
                "operation_id": "acceptance-denied-kb-unarchive-001",
            },
            "send_public_reply": {
                "ticket_id": 1,
                "text": "Denied fake public reply",
                "operation_id": "acceptance-denied-public-reply-001",
            },
            "create_credential": {
                "name": "Denied credential",
                "client_id": 0,
                "operation_id": "acceptance-denied-credential-create-001",
            },
            "update_credential": {
                "credential_id": 1,
                "client_id": 0,
                "name": "Denied update",
                "operation_id": "acceptance-denied-credential-update-001",
            },
            # Local writes: no operation_id, by design (tools/collaboration.py).
            "claim_work_package": {"ticket_id": 1},
            "release_work_package": {"ticket_id": 1},
            "handover_work_package": {"ticket_id": 1, "to_identity": "reader"},
            "list_work_claims": {},
            "request_credential_metadata_access": {"credential_id": 1},
        }
        async with app.client("reader") as reader:
            tools = await reader.list_tools()
        names = {tool.name for tool in tools.tools}
        assert names == set(args_by_tool)
        async with httpx.AsyncClient(base_url=app.base_url) as unauthenticated:
            for name in sorted(names):
                response = await unauthenticated.post(
                    "/mcp",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": name,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args_by_tool[name]},
                    },
                )
                assert response.status_code == 401, name

        # A reader is refused everything that changes state, whether the change lands in
        # ITFlow (MUTATIONS) or only in this server's own store (LOCAL_WRITES).
        mutation_names = {tool.value for tool in (*MUTATIONS, *LOCAL_WRITES)}
        request_count = len(app.kit.fake.requests)
        for name in sorted(mutation_names):
            result = await app.call("reader", name, args_by_tool[name])
            assert result.error and result.error.code is ErrorCode.FORBIDDEN, name
        assert len(app.kit.fake.requests) == request_count

        for name in sorted(names):
            malicious = {
                **args_by_tool[name],
                "endpoint": "task_approvals/approve.php",
                "method": "DELETE",
            }
            result = await app.call("orchestrator", name, malicious)
            assert result.error and result.error.code is ErrorCode.INVALID_INPUT, name
        assert len(app.kit.fake.requests) == request_count

        app.settings = replace(app.settings, read_only=True)
        app.kit.app.policy._settings = app.settings
        for tool in (*MUTATIONS, *LOCAL_WRITES):
            role = (
                "executor"
                if tool
                in {
                    ToolName.ADD_INTERNAL_NOTE,
                    ToolName.LOG_WORK,
                    ToolName.REPORT_BLOCKER,
                    ToolName.REQUEST_APPROVAL,
                    ToolName.COMPLETE_TASK,
                    ToolName.CLAIM_WORK_PACKAGE,
                    ToolName.RELEASE_WORK_PACKAGE,
                    ToolName.HANDOVER_WORK_PACKAGE,
                }
                else "orchestrator"
            )
            result = await app.call(role, tool.value, args_by_tool[tool.value])
            assert result.error and result.error.code is ErrorCode.FORBIDDEN, tool.value

        app.settings = replace(app.settings, read_only=False)
        app.kit.app.policy._settings = app.settings
        hidden_project = app.kit.fake.seed_project(project_id=18, project_client_id=18)
        hidden_ticket = app.kit.fake.seed_ticket(
            ticket_id=18, ticket_client_id=18, ticket_project_id=hidden_project["project_id"]
        )
        hidden_task = app.kit.fake.seed_task(
            task_id=18, task_ticket_id=hidden_ticket["ticket_id"], ticket_client_id=18
        )
        app.kit.fake.seed_client(client_id=18, name="Private client 18")
        app.kit.fake.seed_document(
            document_id=18,
            document_client_id=18,
            document_name="Private document 18",
            document_content="Private document body",
        )
        hidden_to_missing = (
            ("get_project", "reader", {"project_id": 18}, {"project_id": 999}),
            ("get_ticket", "reader", {"ticket_id": 18}, {"ticket_id": 999}),
            (
                "list_project_tickets",
                "reader",
                {"project_id": 18},
                {"project_id": 999},
            ),
            (
                "get_project_status",
                "reader",
                {"project_id": 18},
                {"project_id": 999},
            ),
            (
                "get_project_wbs",
                "reader",
                {"project_id": 18},
                {"project_id": 999},
            ),
            (
                "prepare_project_closure",
                "orchestrator",
                {"project_id": 18},
                {"project_id": 999},
            ),
            (
                "apply_project_template",
                "orchestrator",
                {
                    "project_id": 18,
                    "template_id": 101,
                    "operation_id": "hidden-template-001",
                },
                {
                    "project_id": 999,
                    "template_id": 101,
                    "operation_id": "missing-template-001",
                },
            ),
            (
                "list_documents",
                "reader",
                {"document_id": 18},
                {"document_id": 999},
            ),
            (
                "update_document",
                "orchestrator",
                {
                    "document_id": 18,
                    "client_id": 18,
                    "markdown": "Private replacement",
                    "operation_id": "hidden-document-update-001",
                },
                {
                    "document_id": 999,
                    "client_id": 18,
                    "markdown": "Private replacement",
                    "operation_id": "missing-document-update-001",
                },
            ),
            (
                "create_project",
                "orchestrator",
                {
                    "project_name": "Private client project",
                    "client_id": 18,
                    "operation_id": "hidden-client-project-001",
                },
                {
                    "project_name": "Private client project",
                    "client_id": 999,
                    "operation_id": "missing-client-project-001",
                },
            ),
            (
                "update_project",
                "orchestrator",
                {"project_id": 18, "project_name": "Hidden", "operation_id": "hidden-project-001"},
                {
                    "project_id": 999,
                    "project_name": "Hidden",
                    "operation_id": "missing-project-001",
                },
            ),
            (
                "archive_project",
                "orchestrator",
                {"project_id": 18, "operation_id": "hidden-project-archive-001"},
                {"project_id": 999, "operation_id": "missing-project-archive-001"},
            ),
            (
                "unarchive_project",
                "orchestrator",
                {"project_id": 18, "operation_id": "hidden-project-unarchive-001"},
                {"project_id": 999, "operation_id": "missing-project-unarchive-001"},
            ),
            (
                "create_work_package",
                "orchestrator",
                {
                    "project_id": 18,
                    "subject": "Hidden",
                    "details": "x",
                    "operation_id": "hidden-package-001",
                },
                {
                    "project_id": 999,
                    "subject": "Hidden",
                    "details": "x",
                    "operation_id": "missing-package-001",
                },
            ),
            ("list_tasks", "reader", {"ticket_id": 18}, {"ticket_id": 999}),
            (
                "get_approval_status",
                "reader",
                {"task_id": hidden_task["task_id"]},
                {"task_id": 999},
            ),
            (
                "update_task",
                "orchestrator",
                {"task_id": 18, "name": "Hidden", "operation_id": "hidden-task-update-001"},
                {"task_id": 999, "name": "Hidden", "operation_id": "missing-task-update-001"},
            ),
            (
                "complete_task",
                "executor",
                {"task_id": 18, "evidence": "Hidden", "operation_id": "hidden-task-complete-001"},
                {"task_id": 999, "evidence": "Hidden", "operation_id": "missing-task-complete-001"},
            ),
            (
                "create_task",
                "orchestrator",
                {"ticket_id": 18, "name": "Hidden", "operation_id": "hidden-task-create-001"},
                {"ticket_id": 999, "name": "Hidden", "operation_id": "missing-task-create-001"},
            ),
            (
                "add_internal_note",
                "executor",
                {"ticket_id": 18, "text": "Hidden", "operation_id": "hidden-note-001"},
                {"ticket_id": 999, "text": "Hidden", "operation_id": "missing-note-001"},
            ),
            (
                "log_work",
                "executor",
                {
                    "ticket_id": 18,
                    "summary": "Hidden",
                    "duration": "00:05:00",
                    "operation_id": "hidden-hours-001",
                },
                {
                    "ticket_id": 999,
                    "summary": "Hidden",
                    "duration": "00:05:00",
                    "operation_id": "missing-hours-001",
                },
            ),
            (
                "report_blocker",
                "executor",
                {
                    "ticket_id": 18,
                    "cause": "Hidden",
                    "impact": "Hidden",
                    "next_action": "Hidden",
                    "operation_id": "hidden-blocker-001",
                },
                {
                    "ticket_id": 999,
                    "cause": "Hidden",
                    "impact": "Hidden",
                    "next_action": "Hidden",
                    "operation_id": "missing-blocker-001",
                },
            ),
            (
                "request_approval",
                "executor",
                {"task_id": 18, "operation_id": "hidden-approval-001"},
                {"task_id": 999, "operation_id": "missing-approval-001"},
            ),
            (
                "update_work_package",
                "orchestrator",
                {"ticket_id": 18, "subject": "Hidden", "operation_id": "hidden-ticket-update-001"},
                {
                    "ticket_id": 999,
                    "subject": "Hidden",
                    "operation_id": "missing-ticket-update-001",
                },
            ),
            (
                "resolve_work_package",
                "orchestrator",
                {"ticket_id": 18, "operation_id": "hidden-resolve-001"},
                {"ticket_id": 999, "operation_id": "missing-resolve-001"},
            ),
            # The claim tools read the ticket from ITFlow before touching their own store,
            # so a ticket outside the scope answers exactly like one that is not there.
            ("claim_work_package", "executor", {"ticket_id": 18}, {"ticket_id": 999}),
            ("release_work_package", "executor", {"ticket_id": 18}, {"ticket_id": 999}),
            (
                "handover_work_package",
                "orchestrator",
                {"ticket_id": 18, "to_identity": "executor"},
                {"ticket_id": 999, "to_identity": "executor"},
            ),
        )
        for tool, role, hidden_args, missing_args in hidden_to_missing:
            hidden = await app.call(role, tool, hidden_args)
            missing = await app.call(role, tool, missing_args)
            hidden_result = hidden.model_dump()
            missing_result = missing.model_dump()
            hidden_result["operation_id"] = None
            missing_result["operation_id"] = None
            assert hidden_result == missing_result, tool

        exceptions = {
            "itflow_health": "Health is a service-level status, not a client entity lookup.",
            "list_clients": "The operation lists only the identity's allowed client set.",
            "list_projects": "The operation lists only the identity's allowed project set.",
            "create_document": (
                "Creation validates a supplied scope and has no hidden entity to look up."
            ),
            "list_credentials": (
                "Credential listings filter each row using its ITFlow client scope."
            ),
            "list_contacts": ("Contact listings filter each row using its ITFlow client scope."),
            "list_assets": ("Asset listings filter each row using its ITFlow client scope."),
            "list_kb_articles": (
                "An article belongs to no single client; the listing is scoped to the client "
                "it is read for."
            ),
            "create_kb_article": (
                "Creation is global by the pinned ITFlow contract and requires an explicit "
                "per-tool global grant."
            ),
            "update_kb_article": (
                "Updates are global by the pinned ITFlow contract and require an explicit "
                "per-tool global grant after an upstream article read."
            ),
            "archive_kb_article": (
                "Archiving is limited to global KB articles and requires an explicit "
                "per-tool global grant after an upstream article read."
            ),
            "unarchive_kb_article": (
                "Unarchiving is limited to global KB articles and requires an explicit "
                "per-tool global grant after an upstream article read."
            ),
            "send_public_reply": (
                "The acceptance fixture leaves public replies unconfigured, so they fail before "
                "upstream reads or writes."
            ),
            "list_categories": (
                "Admin > Lists picker values are reference data with no client entity at all."
            ),
            "list_software": ("Software listings filter each row using its ITFlow client scope."),
            "list_work_claims": (
                "Claims are this server's own rows; the listing filters each one by the "
                "ITFlow scope recorded when it was claimed."
            ),
            "create_credential": (
                "Creation validates a supplied client scope and has no existing entity to hide."
            ),
            "update_credential": (
                "Credential update is covered by a dedicated hidden-versus-missing check."
            ),
            "request_credential_metadata_access": (
                "A local ID-only request receipt is independent of client/project/ticket scope."
            ),
        }
        hidden_case_tools = {tool for tool, *_ in hidden_to_missing}
        assert names == hidden_case_tools | set(exceptions)
        assert all(reason for reason in exceptions.values())

        allowed_paths = {endpoint.value for endpoint in (*ReadEndpoint, *WriteEndpoint)}
        assert all(request["path"] in allowed_paths for request in app.kit.fake.requests)
        assert not any(
            "approve.php" in request["path"] or "delete" in request["path"].lower()
            for request in app.kit.fake.requests
        )


@pytest.mark.anyio
async def test_A12_hidden_document_update_matches_missing(tmp_path: Path) -> None:
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        app.kit.fake.seed_document(
            document_id=18,
            document_client_id=18,
            document_name="Hidden document",
            document_content="Existing Markdown",
        )
        hidden = await app.call(
            "orchestrator",
            "update_document",
            {
                "document_id": 18,
                "client_id": 18,
                "markdown": "Hidden content",
                "operation_id": "hidden-document-update-001",
            },
        )
        missing = await app.call(
            "orchestrator",
            "update_document",
            {
                "document_id": 999,
                "client_id": 18,
                "markdown": "Hidden content",
                "operation_id": "missing-document-update-001",
            },
        )
        hidden_result = hidden.model_dump()
        missing_result = missing.model_dump()
        hidden_result["operation_id"] = None
        missing_result["operation_id"] = None
        assert hidden_result == missing_result


@pytest.mark.anyio
async def test_A12_malformed_entity_row_is_internal_without_echoing_content(
    tmp_path: Path,
) -> None:
    private_content = "MALFORMED_ROW_PRIVATE_CONTENT"
    async with acceptance(tmp_path, scopes={"client_ids": [0], "project_ids": [1]}) as app:
        app.kit.fake.seed_project(
            project_id=50,
            project_client_id=0,
            project_name=None,
            project_description=private_content,
        )
        result = await app.call("reader", "get_project", {"project_id": 50})
        assert result.error and result.error.code is ErrorCode.INTERNAL
        assert private_content not in str(result.model_dump())


@pytest.mark.anyio
async def test_A13_every_upstream_endpoint_handles_error_shapes_without_leaking_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "UPSTREAM_PRIVATE_ERROR_SENTINEL"
    fault_kinds = ("success_false", "403", "429", "read_timeout", "invalid_json", "cloudflare_403")
    async with acceptance(
        tmp_path,
        scopes={"client_ids": [0], "project_ids": [1], "ticket_ids": [1]},
        approver=2,
    ) as app:
        project = app.kit.fake.seed_project(project_id=1, project_client_id=0)
        ticket = app.kit.fake.seed_ticket(
            ticket_id=1, ticket_client_id=0, ticket_project_id=project["project_id"]
        )
        task = app.kit.fake.seed_task(
            task_id=1, task_ticket_id=ticket["ticket_id"], ticket_client_id=0
        )
        app.kit.fake.seed_document(document_id=1, document_client_id=0)
        fake = app.kit.fake
        original_fault = fake._fault

        def fault_response(fault: str, request: Any, rule: Any = None) -> Any:
            if fault == "success_false":
                return JSONResponse({"success": "False", "message": sentinel}, status_code=200)
            return original_fault(fault, request, rule)

        monkeypatch.setattr(fake, "_fault", fault_response)
        read_calls: dict[ReadEndpoint, tuple[str, str, dict[str, Any]]] = {
            ReadEndpoint.CLIENTS: ("reader", "list_clients", {}),
            ReadEndpoint.PROJECTS: ("reader", "get_project", {"project_id": 1}),
            ReadEndpoint.TICKETS: ("reader", "get_ticket", {"ticket_id": 1}),
            ReadEndpoint.TASKS: ("reader", "list_tasks", {"ticket_id": 1}),
            ReadEndpoint.TICKET_REPLIES: (
                "reader",
                "get_ticket",
                {"ticket_id": 1, "include_notes": True},
            ),
            ReadEndpoint.DOCUMENTS: ("reader", "list_documents", {"client_id": 0}),
        }
        write_calls: dict[WriteEndpoint, tuple[str, str, dict[str, Any]]] = {
            WriteEndpoint.PROJECTS_CREATE: (
                "orchestrator",
                "create_project",
                {"project_name": "Fault project", "client_id": 0},
            ),
            WriteEndpoint.PROJECTS_UPDATE: (
                "orchestrator",
                "update_project",
                {"project_id": 1, "project_name": "Changed project"},
            ),
            WriteEndpoint.PROJECTS_APPLY_TEMPLATE: (
                "orchestrator",
                "apply_project_template",
                {"project_id": 1, "template_id": 101},
            ),
            WriteEndpoint.TICKETS_CREATE: (
                "orchestrator",
                "create_work_package",
                {"project_id": 1, "subject": "Fault ticket", "details": "Synthetic"},
            ),
            WriteEndpoint.TICKETS_UPDATE: (
                "orchestrator",
                "update_work_package",
                {"ticket_id": 1, "subject": "Fault ticket update"},
            ),
            WriteEndpoint.TICKETS_RESOLVE: (
                "orchestrator",
                "resolve_work_package",
                {"ticket_id": 1},
            ),
            WriteEndpoint.TASKS_CREATE: (
                "orchestrator",
                "create_task",
                {"ticket_id": 1, "name": "Fault task"},
            ),
            WriteEndpoint.TASKS_UPDATE: (
                "orchestrator",
                "update_task",
                {"task_id": 1, "name": "Fault task update"},
            ),
            WriteEndpoint.TASKS_COMPLETE: (
                "executor",
                "complete_task",
                {"task_id": 1, "evidence": "Fault evidence"},
            ),
            WriteEndpoint.TICKET_REPLIES_CREATE: (
                "executor",
                "add_internal_note",
                {"ticket_id": 1, "text": "Fault note"},
            ),
            WriteEndpoint.TASK_APPROVALS_CREATE: (
                "executor",
                "request_approval",
                {"task_id": 1},
            ),
            WriteEndpoint.DOCUMENTS_CREATE: (
                "orchestrator",
                "create_document",
                {"name": "Fault document", "markdown": "Synthetic", "client_id": 0},
            ),
            WriteEndpoint.DOCUMENTS_UPDATE: (
                "orchestrator",
                "update_document",
                {"document_id": 1, "client_id": 0, "markdown": "Changed document"},
            ),
        }
        for endpoint, (role, tool, arguments) in [*read_calls.items(), *write_calls.items()]:
            is_write = isinstance(endpoint, WriteEndpoint)
            for fault_kind in fault_kinds:
                op_args = dict(arguments)
                if is_write:
                    op_args["operation_id"] = f"acceptance-api-{len(fake.requests)}-{fault_kind}"
                if fault_kind == "success_false":
                    fake.faults.append(
                        {
                            "path": endpoint.value,
                            "at": fake.calls[endpoint.value] + 1,
                            "fault": fault_kind,
                            "after": False,
                            "remaining": 1,
                            "retry_after": 0,
                        }
                    )
                else:
                    fake.inject_fault(endpoint, fault_kind, retry_after=0)
                result = await app.call(role, tool, op_args)
                assert sentinel not in str(result.model_dump()), (endpoint, fault_kind)
                assert sentinel not in result.model_dump_json(), (endpoint, fault_kind)
        assert task["task_id"] == 1


@pytest.mark.anyio
async def test_A15_process_restart_reconciles_write_applied_before_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [0], "project_ids": [1]},
        loopback=True,
    ) as kit:
        fake = kit.fake

        async def waiting_body() -> AsyncIterator[bytes]:
            entered.set()
            await release.wait()
            yield b"{}"

        monkeypatch.setattr(
            fake,
            "_fault_stream",
            lambda _fault: StreamingResponse(waiting_body(), media_type="application/json"),
        )
        fake.inject_fault(WriteEndpoint.PROJECTS_CREATE, "read_timeout", after=True)

        # Release the kit-owned stack while keeping its loopback fake alive for the subprocess.
        assert kit._client is not None and kit._api is not None and kit._database is not None
        await kit._client.__aexit__(None, None, None)
        kit._client = None
        await kit._api.aclose()
        kit._api = None
        await kit._database.close()
        kit._database = None

        script = textwrap.dedent(
            """
            import asyncio
            import sys
            from contextlib import asynccontextmanager
            import miautrix_itflow_mcp.__main__ as entry
            from miautrix_itflow_mcp.client import HttpxITFlowApi
            from miautrix_itflow_mcp.identity import StdioIdentityProvider
            from miautrix_itflow_mcp.policy import DefaultPolicy
            from miautrix_itflow_mcp.ports import AppContext
            from miautrix_itflow_mcp.runner import OperationRunner
            from miautrix_itflow_mcp.storage import Database

            @asynccontextmanager
            async def context(settings):
                api = HttpxITFlowApi(settings)
                database = Database(settings.db_path)
                await database.start()
                identities = StdioIdentityProvider(settings)
                policy = DefaultPolicy(settings, database)
                runner = OperationRunner(identities, policy, api, database)
                try:
                    yield AppContext(settings, api, policy, runner, identities)
                finally:
                    await runner.shutdown()
                    await api.aclose()
                    await database.close()

            entry._build_context = context
            raise SystemExit(entry.main())
            """
        )
        env = os.environ.copy()
        env.update(
            {
                "ITFLOW_BASE_URL": kit.settings.itflow_base_url,
                "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
                "ITFLOW_API_KEY": fake.api_key,
                "MCP_ALLOWED_CLIENT_IDS": "0",
                "MCP_ALLOWED_PROJECT_IDS": "1",
                "MCP_DB_PATH": str(kit.db_path),
                "MCP_IDENTITIES_FILE": str(kit.settings.identities_file),
                "MCP_STDIO_IDENTITY": "orchestrator",
                "MCP_TRANSPORT": "stdio",
                "MCP_READ_ONLY": "false",
            }
        )

        async def start_process() -> asyncio.subprocess.Process:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                script,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": LATEST_PROTOCOL_VERSION,
                                "capabilities": {},
                                "clientInfo": {"name": "acceptance", "version": "1"},
                            },
                        }
                    )
                    + "\n"
                ).encode()
            )
            await process.stdin.drain()
            init_line = await asyncio.wait_for(process.stdout.readline(), timeout=10)
            assert json.loads(init_line)["result"]["protocolVersion"]
            process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            await process.stdin.drain()
            return process

        operation = {
            "project_name": "Crash-window project",
            "client_id": 0,
            "operation_id": "acceptance-process-crash-001",
        }

        async def invoke(process: asyncio.subprocess.Process) -> dict[str, Any]:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "create_project", "arguments": operation},
                        }
                    )
                    + "\n"
                ).encode()
            )
            await process.stdin.drain()
            line = await asyncio.wait_for(process.stdout.readline(), timeout=15)
            return json.loads(line)

        first_process = await start_process()
        first_call = asyncio.create_task(invoke(first_process))
        try:
            await asyncio.wait_for(entered.wait(), timeout=15)
            assert len(fake.rows["projects"]) == 1
            first_process.kill()
            # Cancel the pipe reader before process exit can deliver EOF. On
            # Linux the EOF wakeup can otherwise win this race and turn the
            # expected cancellation into JSONDecodeError.
            first_call.cancel()
            await first_process.wait()
            with pytest.raises(asyncio.CancelledError):
                await first_call
        finally:
            release.set()
            if first_process.returncode is None:
                first_process.kill()
                await first_process.wait()
        second_process = await start_process()
        try:
            response = await invoke(second_process)
            result = ToolResult.model_validate(response["result"]["structuredContent"])
            assert result.ok
            assert len(fake.rows["projects"]) == 1
            assert (
                sum(
                    request["method"] == "POST" and request["path"] == WriteEndpoint.PROJECTS_CREATE
                    for request in fake.requests
                )
                == 1
            )
        finally:
            second_process.kill()
            await second_process.wait()
