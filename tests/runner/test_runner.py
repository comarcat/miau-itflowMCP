from __future__ import annotations

import asyncio
import json
import logging

import pytest

from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamUncertain
from miautrix_itflow_mcp.models import Identity, Role, Scope, ToolName, Verification
from miautrix_itflow_mcp.ports import (
    Plan,
    ReadOutcome,
    ScopedItem,
    Step,
    VerifiedEntity,
    WriteResult,
)
from miautrix_itflow_mcp.runner import OperationRunner
from miautrix_itflow_mcp.storage import Database


class Identities:
    def current(self):
        return Identity("fake-orchestrator", Role.ORCHESTRATOR, frozenset({0}))


class MissingIdentity:
    def current(self):
        raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is required.")


class Policy:
    def authorize_tool(self, identity, tool):
        return None

    def authorize_scope(self, identity, tool, scope):
        if not self.allows(identity, scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")

    def allows(self, identity, scope):
        return scope.client_id == 0


class API:
    def __init__(self, *, fail_verify=False, fail_write=None):
        self.posts = 0
        self.fail_verify = fail_verify
        self.fail_write = fail_write
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def write(self, endpoint, body):
        self.posts += 1
        self.entered.set()
        if self.release.is_set():
            await self.release.wait()
        if self.fail_write:
            raise self.fail_write
        return WriteResult(301, 1)


def build_step(api, name="create"):
    async def verify(write_result):
        if api.fail_verify:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Read failed.", True)
        return VerifiedEntity(
            write_result.insert_id or 301, {"project_id": write_result.insert_id or 301}
        )

    async def reconcile():
        return None

    return Step(
        name, next(iter(WriteEndpoint)), {"client_id": 0, "project_id": 301}, verify, reconcile
    )


def build_plan(api, steps=None, precheck=None):
    return Plan("project", Scope(0), steps or [build_step(api)], precheck=precheck)


async def make_runner(tmp_path, api):
    db = Database(tmp_path / "runner.sqlite")
    await db.start()
    runner = OperationRunner(Identities(), Policy(), api, db)
    return runner, db


@pytest.mark.anyio
async def test_denied_and_unauthenticated_calls_are_audited(tmp_path):
    api = API()
    db = Database(tmp_path / "denied.sqlite")
    await db.start()

    class DeniedPolicy(Policy):
        def authorize_tool(self, identity, tool):
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")

    denied_runner = OperationRunner(Identities(), DeniedPolicy(), api, db)
    read = await denied_runner.read(ToolName.GET_TICKET, lambda identity: _outcome(None))
    assert read.error.code is ErrorCode.FORBIDDEN
    denied_mutation = await denied_runner.mutate(
        ToolName.CREATE_PROJECT,
        "denied-op-001",
        {"x": 1},
        lambda identity, ref: _outcome(None),
    )
    assert denied_mutation.error.code is ErrorCode.FORBIDDEN
    unauth_runner = OperationRunner(MissingIdentity(), Policy(), api, db)
    unauth = await unauth_runner.mutate(
        ToolName.CREATE_PROJECT,
        "unauth-op-001",
        {"x": 1},
        lambda identity, ref: _outcome(None),
    )
    assert unauth.error.code is ErrorCode.UNAUTHENTICATED
    rows = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT identity,tool,outcome,error_code FROM audit ORDER BY id"
        ).fetchall()
    )
    assert [(row[0], row[2], row[3]) for row in rows] == [
        ("fake-orchestrator", "denied", "forbidden"),
        ("fake-orchestrator", "denied", "forbidden"),
        ("unauthenticated", "denied", "unauthenticated"),
    ]
    await denied_runner.shutdown()
    await unauth_runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_many_concurrent_same_operation_posts_once_and_mismatch_rejected(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    prepare_calls = 0

    async def prepare(identity, ref):
        nonlocal prepare_calls
        prepare_calls += 1
        return build_plan(api)

    results = await asyncio.gather(
        *[
            runner.mutate(ToolName.CREATE_PROJECT, "same-op-001", {"name": "x"}, prepare)
            for _ in range(24)
        ]
    )
    assert api.posts == 1
    assert sum(result.ok for result in results) == 1
    assert all(
        result.error.code is ErrorCode.OPERATION_IN_PROGRESS for result in results if not result.ok
    )
    audit_count = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT COUNT(*) FROM audit WHERE operation_id='same-op-001'"
        ).fetchone()[0]
    )
    assert audit_count == len(results)
    mismatch = await runner.mutate(ToolName.CREATE_PROJECT, "same-op-001", {"name": "y"}, prepare)
    assert mismatch.error.code is ErrorCode.OPERATION_MISMATCH
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_success_replay_skips_prepare_and_reauthorizes_saved_scope(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    first = await runner.mutate(ToolName.CREATE_PROJECT, "replay-op-001", {"x": 1}, prepare)

    async def forbidden_prepare(identity, ref):
        pytest.fail("replay must not call prepare")

    replay = await runner.mutate(
        ToolName.CREATE_PROJECT, "replay-op-001", {"x": 1}, forbidden_prepare
    )
    assert first.ok and replay.ok and api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unknown_reconcile_miss_never_posts_again(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    api.fail_write = UpstreamUncertain()
    result = await runner.mutate(ToolName.CREATE_PROJECT, "unknown-op-001", {"x": 1}, prepare)
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert api.posts == 1
    api.fail_write = None
    result = await runner.mutate(ToolName.CREATE_PROJECT, "unknown-op-001", {"x": 1}, prepare)
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert api.posts == 1
    assert (await db.lookup("fake-orchestrator", "unknown-op-001"))["status"] == "unknown"
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unknown_reconcile_error_stays_unknown_without_post(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def reconcile_error():
        raise AppError(ErrorCode.CONFLICT, "Multiple matches need review.")

    async def prepare(identity, ref):
        step = build_step(api)
        return build_plan(
            api,
            [Step(step.name, step.endpoint, step.body, step.verify, reconcile_error)],
        )

    api.fail_write = UpstreamUncertain()
    first = await runner.mutate(ToolName.CREATE_PROJECT, "reconcile-op-001", {"x": 1}, prepare)
    assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
    api.fail_write = None
    second = await runner.mutate(ToolName.CREATE_PROJECT, "reconcile-op-001", {"x": 1}, prepare)
    assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert api.posts == 1
    assert (await db.lookup("fake-orchestrator", "reconcile-op-001"))["status"] == "unknown"
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_written_crash_checkpoint_reconciles_and_never_reposts(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    payload = {"x": 1}
    import miautrix_itflow_mcp.runner as runner_module

    digest = runner_module._payload_hash(ToolName.CREATE_PROJECT, payload)
    await db.reserve(
        "fake-orchestrator",
        "written-op-001",
        ToolName.CREATE_PROJECT.value,
        digest,
        {"client_id": 0, "project_id": 301, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "create_project",
            "operation_id": "written-op-001",
            "payload_hash": digest,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_step("fake-orchestrator", "written-op-001", "create", "written", 301, {})
    await db.set_status("fake-orchestrator", "written-op-001", "unknown")

    async def prepare(identity, ref):
        return build_plan(api)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "written-op-001", payload, prepare)
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_reconciled_project_after_pre_written_crash_is_registered(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    payload = {"x": 1}
    import miautrix_itflow_mcp.runner as runner_module

    digest = runner_module._payload_hash(ToolName.CREATE_PROJECT, payload)
    await db.reserve(
        "fake-orchestrator",
        "project-reconcile-001",
        ToolName.CREATE_PROJECT.value,
        digest,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "create_project",
            "operation_id": "project-reconcile-001",
            "payload_hash": digest,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_step("fake-orchestrator", "project-reconcile-001", "create", "attempting")
    await db.set_status("fake-orchestrator", "project-reconcile-001", "unknown")

    async def reconcile():
        return VerifiedEntity(777, {"project_id": 777})

    async def prepare(identity, ref):
        step = build_step(api)
        return build_plan(
            api,
            [Step(step.name, step.endpoint, step.body, step.verify, reconcile)],
        )

    result = await runner.mutate(ToolName.CREATE_PROJECT, "project-reconcile-001", payload, prepare)
    assert result.ok and result.entity_id == 777
    assert api.posts == 0
    assert db.is_created_by_mcp(777)
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_result_persistence_failure_is_recoverable_without_post(tmp_path, monkeypatch):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    original = db.set_status
    fail_once = True

    async def flaky_status(identity, op_id, status, **fields):
        nonlocal fail_once
        if status == "succeeded" and fail_once:
            fail_once = False
            raise OSError("database write error private details")
        await original(identity, op_id, status, **fields)

    monkeypatch.setattr(db, "set_status", flaky_status)

    async def prepare(identity, ref):
        return build_plan(api)

    first = await runner.mutate(ToolName.CREATE_PROJECT, "persist-op-001", {"x": 1}, prepare)
    assert not first.ok
    assert (await db.lookup("fake-orchestrator", "persist-op-001"))["status"] == "unknown"
    second = await runner.mutate(ToolName.CREATE_PROJECT, "persist-op-001", {"x": 1}, prepare)
    assert second.ok and api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_precheck_failure_is_audited_without_reservation_or_post(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def precheck():
        raise AppError(ErrorCode.CONFLICT, "The task name is already used.")

    async def prepare(identity, ref):
        return build_plan(api, precheck=precheck)

    result = await runner.mutate(ToolName.CREATE_TASK, "precheck-op-001", {"name": "same"}, prepare)
    assert result.error.code is ErrorCode.CONFLICT
    assert api.posts == 0
    assert await db.lookup("fake-orchestrator", "precheck-op-001") is None
    rows = await asyncio.to_thread(
        lambda: db._connection.execute("SELECT outcome FROM audit").fetchall()
    )
    assert len(rows) == 1 and rows[0][0] == "failed"
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_already_satisfied_returns_without_post_or_precheck(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def precheck():
        pytest.fail("precheck must not run for already satisfied state")

    async def prepare(identity, ref):
        return Plan(
            "task",
            Scope(0, ticket_id=25),
            [],
            already_satisfied=VerifiedEntity(99, {"task_id": 99, "completed": True}),
            precheck=precheck,
        )

    result = await runner.mutate(
        ToolName.COMPLETE_TASK, "satisfied-op-001", {"task_id": 99}, prepare
    )
    assert result.ok and result.verification is Verification.NOT_APPLICABLE
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_verify_failure_returns_pending_with_known_id_and_persists_written(tmp_path):
    api = API(fail_verify=True)
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "verify-op-001", {"x": 1}, prepare)
    assert result.ok and result.entity_id == 301
    assert result.verification is Verification.PENDING
    assert await db.step_status("fake-orchestrator", "verify-op-001", "create") == "succeeded"
    assert api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unexpected_write_exception_is_unknown_not_failed(tmp_path, caplog):
    api = API(fail_write=RuntimeError("unsafe upstream detail secret"))
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "exception-op-001", {"x": 1}, prepare)
    assert result.error.code is ErrorCode.INTERNAL
    operation = await db.lookup("fake-orchestrator", "exception-op-001")
    assert operation["status"] == "unknown"
    assert "unsafe upstream detail secret" not in caplog.text
    assert "unsafe upstream detail secret" not in json.dumps(operation)
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_cancellation_during_post_does_not_cancel_reserved_operation(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    request = asyncio.create_task(
        runner.mutate(ToolName.CREATE_PROJECT, "cancel-op-001", {"x": 1}, prepare)
    )
    await api.entered.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    api.release.set()
    await runner.shutdown()
    row = await db.lookup("fake-orchestrator", "cancel-op-001")
    assert api.posts == 1
    assert row["status"] == "succeeded"
    await db.close()


@pytest.mark.anyio
async def test_audit_never_contains_tokens_notes_or_evidence_and_payload_rejects_non_json(
    tmp_path, caplog
):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    token, note, evidence = "FAKE_TOKEN_X9", "private note text", "evidence details"

    async def prepare(identity, ref):
        return build_plan(api)

    with caplog.at_level(logging.DEBUG):
        result = await runner.mutate(
            ToolName.CREATE_PROJECT,
            "secret-op-001",
            {"token": token, "note": note, "evidence": evidence},
            prepare,
        )
        assert result.ok
    audit_rows = await asyncio.to_thread(
        lambda: db._connection.execute("SELECT * FROM audit").fetchall()
    )
    assert len(audit_rows) == 1
    stored_rows = await asyncio.to_thread(
        lambda: [
            dict(db._connection.execute("SELECT * FROM operations").fetchone()),
            *[
                dict(row)
                for row in db._connection.execute("SELECT * FROM operation_steps").fetchall()
            ],
        ]
    )
    serialized = json.dumps([dict(row) for row in audit_rows] + stored_rows) + caplog.text
    assert all(secret not in serialized for secret in (token, note, evidence))
    latest_audit = dict(audit_rows[-1])
    assert latest_audit["client_id"] == 0
    assert latest_audit["project_id"] == 301
    assert latest_audit["entity_id"] == 301
    assert latest_audit["correlation_id"] == "secret-op-001"
    bad = await runner.mutate(ToolName.CREATE_PROJECT, "nonjson-op-001", {"x": object()}, prepare)
    assert bad.error.code is ErrorCode.INVALID_INPUT
    bad_key = await runner.mutate(ToolName.CREATE_PROJECT, "bad-key-op-001", {1: "value"}, prepare)
    assert bad_key.error.code is ErrorCode.INVALID_INPUT
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_two_step_resume_skips_written_step(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    first = build_step(api, "evidence")
    second = build_step(api, "complete")

    async def prepare(identity, ref):
        return build_plan(api, [first, second])

    result = await runner.mutate(ToolName.COMPLETE_TASK, "multi-op-001", {"x": 1}, prepare)
    assert result.ok
    assert api.posts == 2
    # A succeeded operation replays without posting either step again.
    replay = await runner.mutate(ToolName.COMPLETE_TASK, "multi-op-001", {"x": 1}, prepare)
    assert replay.ok and api.posts == 2
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_retry_resumes_second_step_without_reposting_first_or_precheck(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        async def forbidden_precheck():
            pytest.fail("precheck must skip an operation with a completed step")

        return build_plan(
            api, [build_step(api, "evidence"), build_step(api, "complete")], forbidden_precheck
        )

    payload = {"x": 1}
    import miautrix_itflow_mcp.runner as runner_module

    digest = runner_module._payload_hash(ToolName.COMPLETE_TASK, payload)
    await db.reserve(
        "fake-orchestrator",
        "resume-op-001",
        ToolName.COMPLETE_TASK.value,
        digest,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "complete_task",
            "operation_id": "resume-op-001",
            "payload_hash": digest,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_step(
        "fake-orchestrator", "resume-op-001", "evidence", "succeeded", 10, {"reply_id": 10}
    )
    await db.set_step("fake-orchestrator", "resume-op-001", "complete", "failed")
    await db.set_status("fake-orchestrator", "resume-op-001", "failed", retryable=1)
    result = await runner.mutate(ToolName.COMPLETE_TASK, "resume-op-001", payload, prepare)
    assert result.ok
    assert api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_reservation_failure_blocks_post(tmp_path, caplog):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    await asyncio.to_thread(
        db._connection.execute,
        "CREATE TRIGGER reject_audit BEFORE INSERT ON audit "
        "BEGIN SELECT RAISE(FAIL, 'secret marker'); END",
    )

    async def prepare(identity, ref):
        return build_plan(api)

    with caplog.at_level(logging.ERROR):
        result = await runner.mutate(
            ToolName.CREATE_PROJECT, "audit-fail-001", {"text": "private"}, prepare
        )
    assert not result.ok
    assert api.posts == 0
    assert "secret marker" not in caplog.text and "private" not in caplog.text
    assert await db.lookup("fake-orchestrator", "audit-fail-001") is None
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_late_audit_failure_does_not_hide_write_result(tmp_path, caplog):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    await asyncio.to_thread(
        db._connection.execute,
        "CREATE TRIGGER reject_final_audit BEFORE UPDATE ON audit "
        "BEGIN SELECT RAISE(FAIL, 'private upstream response'); END",
    )

    async def prepare(identity, ref):
        return build_plan(api)

    with caplog.at_level(logging.ERROR):
        result = await runner.mutate(ToolName.CREATE_PROJECT, "late-audit-001", {"x": 1}, prepare)
    assert result.ok and result.entity_id == 301
    assert api.posts == 1
    assert db.is_created_by_mcp(301)
    assert "private upstream response" not in caplog.text
    assert "audit persistence failed" in caplog.text
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_read_single_scope_and_listing_filter_are_runner_enforced(tmp_path):
    runner, db = await make_runner(tmp_path, API())
    denied = await runner.read(
        ToolName.GET_TICKET,
        lambda identity: _outcome(ReadOutcome.single("ticket", 8, {"id": 8}, Scope(7))),
    )
    assert denied.error.code is ErrorCode.NOT_FOUND
    listing = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(
            ReadOutcome.listing(
                "projects",
                [
                    ScopedItem(Scope(0), {"id": 1}),
                    ScopedItem(Scope(9), {"id": 2}),
                ],
            )
        ),
    )
    assert listing.ok and listing.data == {"items": [{"id": 1}]}
    invalid_health = await runner.read(
        ToolName.GET_TICKET,
        lambda identity: _outcome(ReadOutcome.unscoped("health", {"alive": True})),
    )
    assert invalid_health.error.code is ErrorCode.INTERNAL
    await runner.shutdown()
    await db.close()


async def _outcome(value):
    return value
