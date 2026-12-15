from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections import deque
from pathlib import Path

import pytest

from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from miautrix_itflow_mcp.models import Identity, Role, Scope, ToolName, Verification
from miautrix_itflow_mcp.ports import (
    Plan,
    ReadOutcome,
    ScopedItem,
    Step,
    VerifiedEntity,
    WriteResult,
)
from miautrix_itflow_mcp.runner import (
    WARNING_AUDIT_FAILED,
    WARNING_AUDIT_PENDING,
    WARNING_EXPIRED,
    OperationRunner,
    _payload_hash,
    _scope_dict,
    _scope_from_record,
)
from miautrix_itflow_mcp.storage import Database

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_global_scope_round_trips_and_legacy_or_malformed_records_fail_closed() -> None:
    source = Scope(0, global_scope=True)
    stored = _scope_dict(source)
    assert stored["global_scope"] is True
    assert _scope_from_record(
        {"client_id": 0, "project_id": None, "ticket_id": None, **stored}
    ).global_scope
    assert not _scope_from_record(
        {"client_id": 0, "project_id": None, "ticket_id": None}
    ).global_scope
    with pytest.raises(ValueError, match="global_scope must be a boolean"):
        Scope(0, global_scope=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="global scope is reserved"):
        Scope(17, global_scope=True)
    for malformed in (2, -1, "true", None):
        with pytest.raises(AppError) as caught:
            _scope_from_record(
                {"client_id": 0, "project_id": None, "ticket_id": None, "global_scope": malformed}
            )
        assert caught.value.code is ErrorCode.INTERNAL


_CRASH_CHILD = r"""
import asyncio, json, os
from pathlib import Path
from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Identity, Role, Scope, ToolName
from miautrix_itflow_mcp.ports import Plan, Step, VerifiedEntity, WriteResult
from miautrix_itflow_mcp.runner import OperationRunner
from miautrix_itflow_mcp.storage import Database

stage = os.environ['CRASH_STAGE']
db_path = Path(os.environ['CRASH_DB'])
marker_path = Path(os.environ['CRASH_MARKER'])
def stop(name):
    if stage == name: os._exit(87)
class CrashDB(Database):
    async def reserve(self, *args, **kwargs):
        result = await super().reserve(*args, **kwargs); stop('reserved'); return result
    async def set_step(self, identity, op_id, name, status, *args, **kwargs):
        await super().set_step(identity, op_id, name, status, *args, **kwargs)
        stop(f'{status}:{name}')
class IDs:
    def current(self): return Identity('matrix', Role.ORCHESTRATOR, frozenset({0}))
class Policy:
    def authorize_tool(self, identity, tool): pass
    def authorize_scope(self, identity, tool, scope):
        if scope.client_id != 0: raise AppError(ErrorCode.NOT_FOUND, 'missing')
    def allows(self, identity, scope): return scope.client_id == 0
class API:
    async def write(self, endpoint, body):
        values = json.loads(marker_path.read_text()) if marker_path.exists() else {}
        name = body['step']; values[name] = values.get(name, 0) + 1
        marker_path.write_text(json.dumps(values)); stop(f'post:{name}')
        return WriteResult(100 + int(name[-1]), 1)
async def main():
    db = CrashDB(db_path); await db.start(); api = API(); steps = []
    for index in (1, 2):
        name = f'step{index}'
        async def verify(wr, name=name, index=index):
            stop(f'verify:{name}'); return VerifiedEntity(100 + index, {'id': 100 + index})
        async def reconcile(name=name, index=index):
            values = json.loads(marker_path.read_text()) if marker_path.exists() else {}
            return VerifiedEntity(100 + index, {'id': 100 + index}) if values.get(name) else None
        steps.append(Step(name, next(iter(WriteEndpoint)), {'step': name}, verify, reconcile))
    plan = Plan('project', Scope(0), steps)
    runner = OperationRunner(IDs(), Policy(), api, db)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        'matrix-operation',
        {'v': 1},
        lambda identity, ref: asyncio.sleep(0, result=plan),
    )
    await runner.shutdown(); await db.close()
    raise SystemExit(0 if result.ok else 2)
asyncio.run(main())
"""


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
@pytest.mark.parametrize(
    ("failure_point", "stored_status"),
    [("lookup", "missing"), ("step_history", "failed"), ("step_history", "unknown")],
)
async def test_unavailable_operation_history_is_not_misreported(
    tmp_path, failure_point, stored_status
):
    api = API()
    db = Database(tmp_path / f"history-{failure_point}.sqlite")
    await db.start()
    if failure_point == "step_history":
        payload = {"project_name": "synthetic"}
        await db.reserve(
            "fake-orchestrator",
            "history-op",
            ToolName.CREATE_PROJECT.value,
            _payload_hash(ToolName.CREATE_PROJECT, payload),
            {"client_id": 0, "project_id": None, "ticket_id": None},
            {
                "identity": "fake-orchestrator",
                "tool": ToolName.CREATE_PROJECT.value,
                "operation_id": "history-op",
                "outcome": "failed",
                "correlation_id": "history-op",
                "duration_ms": 0,
                "audit_key": "history-seed",
            },
        )
        await db.set_status(
            "fake-orchestrator",
            "history-op",
            stored_status,
            retryable=1,
        )

        async def broken_history(*args, **kwargs):
            raise sqlite3.OperationalError("synthetic history failure")

        db.has_attempted_step = broken_history
    else:

        async def broken_lookup(*args, **kwargs):
            raise sqlite3.OperationalError("synthetic lookup failure")

        db.lookup = broken_lookup
    runner = OperationRunner(Identities(), Policy(), api, db)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        "history-op",
        {"project_name": "synthetic"},
        lambda identity, ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert not result.ok
    if stored_status == "unknown":
        assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert result.error.retryable is False
    else:
        assert result.error.code is ErrorCode.INTERNAL
        assert result.error.retryable is True
        assert "No request was sent" in result.error.message
        assert "same operation ID" in result.error.message
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_recovered_reservation_without_attempt_retries_same_id(tmp_path):
    path = tmp_path / "recovered-before-attempt.sqlite"
    payload = {"project_name": "synthetic"}
    operation_id = "recovered-no-attempt-001"
    digest = _payload_hash(ToolName.CREATE_PROJECT, payload)
    db = Database(path)
    await db.start()
    await db.reserve(
        "fake-orchestrator",
        operation_id,
        ToolName.CREATE_PROJECT.value,
        digest,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": ToolName.CREATE_PROJECT.value,
            "operation_id": operation_id,
            "payload_hash": digest,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.close()

    db = Database(path)
    await db.start()
    api = API()
    api.release.set()
    runner = OperationRunner(Identities(), Policy(), api, db)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        operation_id,
        payload,
        lambda _identity, _ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert result.ok and api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_A10_A17_many_concurrent_same_operation_posts_once_and_mismatch_rejected(tmp_path):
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
    assert all(
        result.ok or result.error.code in {ErrorCode.OPERATION_IN_PROGRESS, ErrorCode.RATE_LIMITED}
        for result in results
    )
    assert all(
        result.error.code in {ErrorCode.OPERATION_IN_PROGRESS, ErrorCode.RATE_LIMITED}
        for result in results
        if not result.ok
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
async def test_success_replay_denies_after_scope_access_is_revoked(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    assert (await runner.mutate(ToolName.CREATE_PROJECT, "replay-denied", {"x": 1}, prepare)).ok

    class DeniedReplayPolicy(Policy):
        def authorize_scope(self, identity, tool, scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")

    runner.policy = DeniedReplayPolicy()

    async def forbidden_prepare(identity, ref):
        pytest.fail("replay must use stored scope without prepare")

    replay = await runner.mutate(
        ToolName.CREATE_PROJECT, "replay-denied", {"x": 1}, forbidden_prepare
    )
    assert replay.error.code is ErrorCode.NOT_FOUND
    assert api.posts == 1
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
    assert await db.step_status("fake-orchestrator", "unknown-op-001", "create") == "unknown"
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
async def test_unknown_operation_with_no_step_row_runs_precheck_and_finishes(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    from miautrix_itflow_mcp.runner import _payload_hash

    digest = _payload_hash(ToolName.CREATE_PROJECT, {"x": 1})
    await db.reserve(
        "fake-orchestrator",
        "unknown-empty-001",
        ToolName.CREATE_PROJECT.value,
        digest,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "create_project",
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_status("fake-orchestrator", "unknown-empty-001", "unknown")
    prechecks = 0

    async def precheck():
        nonlocal prechecks
        prechecks += 1

    async def prepare(identity, ref):
        return build_plan(api, precheck=precheck)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "unknown-empty-001", {"x": 1}, prepare)
    assert result.ok and api.posts == 1 and prechecks == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_failed_step_does_not_suppress_precheck_on_retry(tmp_path):
    api = API(fail_write=UpstreamRejected(retryable=True))
    runner, db = await make_runner(tmp_path, api)
    checks = 0

    async def precheck():
        nonlocal checks
        checks += 1

    async def prepare(identity, ref):
        return build_plan(api, precheck=precheck)

    first = await runner.mutate(ToolName.CREATE_TASK, "failed-step-001", {"x": 1}, prepare)
    assert (
        not first.ok
        and await db.step_status("fake-orchestrator", "failed-step-001", "create") == "failed"
    )
    api.fail_write = None
    api.release.set()
    second = await runner.mutate(ToolName.CREATE_TASK, "failed-step-001", {"x": 1}, prepare)
    assert second.ok and checks == 2 and api.posts == 2
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_reconcile_conflict_is_unknown_and_explains_human_review(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    from miautrix_itflow_mcp.runner import _payload_hash

    digest = _payload_hash(ToolName.CREATE_PROJECT, {"x": 1})
    await db.reserve(
        "fake-orchestrator",
        "conflict-reconcile-001",
        "create_project",
        digest,
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "create_project",
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_step("fake-orchestrator", "conflict-reconcile-001", "create", "attempting")
    await db.set_status("fake-orchestrator", "conflict-reconcile-001", "unknown")

    async def prepare(identity, ref):
        step = build_step(api)

        async def conflict():
            raise AppError(ErrorCode.CONFLICT, "Several candidates.")

        return build_plan(api, [Step(step.name, step.endpoint, step.body, step.verify, conflict)])

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "conflict-reconcile-001", {"x": 1}, prepare
    )
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert "Several candidates match" in result.error.message
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_shutdown_refuses_new_mutations_before_reservation(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    await runner.shutdown()

    async def forbidden_prepare(identity, ref):
        pytest.fail("shutdown must reject before prepare")

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "shutdown-op-001", {"x": 1}, forbidden_prepare
    )
    assert result.error.code is ErrorCode.OPERATION_IN_PROGRESS
    assert result.error.retryable
    assert await db.lookup("fake-orchestrator", "shutdown-op-001") is None
    await db.close()


@pytest.mark.anyio
async def test_mutation_authorizes_scope_after_prepare_before_reservation(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        plan = build_plan(api)
        return Plan(plan.entity_type, Scope(99), plan.steps)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "scope-after-prepare", {"x": 1}, prepare)
    assert result.error.code is ErrorCode.NOT_FOUND
    assert api.posts == 0
    assert await db.lookup("fake-orchestrator", "scope-after-prepare") is None
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_stored_nonretryable_rejection_is_not_retried(tmp_path):
    api = API(fail_write=UpstreamRejected())
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        return build_plan(api)

    first = await runner.mutate(ToolName.CREATE_PROJECT, "definitive-failure", {"x": 1}, prepare)
    api.fail_write = None
    second = await runner.mutate(ToolName.CREATE_PROJECT, "definitive-failure", {"x": 1}, prepare)
    assert first.error.code is ErrorCode.UPSTREAM_REJECTED
    assert second.error.code is ErrorCode.UPSTREAM_REJECTED
    assert api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_listing_parent_is_authorized_before_items_are_returned(tmp_path):
    runner, db = await make_runner(tmp_path, API())
    result = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(
            ReadOutcome.listing("projects", [ScopedItem(Scope(0), {"id": 1})], parent=Scope(9))
        ),
    )
    assert result.error.code is ErrorCode.NOT_FOUND
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_records_client_project_and_ticket_scope(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)

    async def prepare(identity, ref):
        plan = build_plan(api)
        return Plan(plan.entity_type, Scope(0, project_id=41, ticket_id=73), plan.steps)

    result = await runner.mutate(ToolName.COMPLETE_TASK, "audit-scope", {"x": 1}, prepare)
    assert result.ok
    row = await asyncio.to_thread(
        lambda: dict(db._connection.execute("SELECT * FROM audit").fetchone())
    )
    assert (row["client_id"], row["project_id"], row["ticket_id"]) == (0, 41, 73)
    await runner.shutdown()
    await db.close()


def test_audit_fields_include_client_project_and_ticket():
    from miautrix_itflow_mcp.runner import _audit_fields

    scope = Scope(0, project_id=41, ticket_id=73)
    fields = _audit_fields(
        Identity("audit", Role.ORCHESTRATOR, frozenset({0})),
        ToolName.COMPLETE_TASK,
        "audit-fields",
        "hash",
        "pending",
        None,
        time.monotonic(),
        scope,
    )
    assert (fields["client_id"], fields["project_id"], fields["ticket_id"]) == (0, 41, 73)


@pytest.mark.anyio
async def test_shutdown_timeout_cancels_owned_operation_into_unknown(tmp_path):
    class BlockingAPI(API):
        async def write(self, endpoint, body):
            self.posts += 1
            self.entered.set()
            await asyncio.Event().wait()

    api = BlockingAPI()
    runner, db = await make_runner(tmp_path, api)
    runner.shutdown_timeout = 0.01

    async def prepare(identity, ref):
        return build_plan(api)

    request = asyncio.create_task(
        runner.mutate(ToolName.CREATE_PROJECT, "shutdown-inflight", {"x": 1}, prepare)
    )
    await api.entered.wait()
    started = time.monotonic()
    await runner.shutdown()
    assert time.monotonic() - started < 0.2
    result = await asyncio.wait_for(request, timeout=0.2)
    row = await db.lookup("fake-orchestrator", "shutdown-inflight")
    assert api.posts == 1
    assert row["status"] == "unknown"
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    await db.close()


@pytest.mark.anyio
async def test_shutdown_deadline_and_post_reservation_close_check(tmp_path, monkeypatch):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    runner.shutdown_timeout = 0.1
    reserve_started = asyncio.Event()
    allow_reserve = asyncio.Event()
    original_reserve = db.reserve

    async def delayed_reserve(*args, **kwargs):
        reserve_started.set()
        try:
            await allow_reserve.wait()
        except asyncio.CancelledError:
            await allow_reserve.wait()
        return await original_reserve(*args, **kwargs)

    monkeypatch.setattr(db, "reserve", delayed_reserve)

    async def prepare(identity, ref):
        return build_plan(api)

    request = asyncio.create_task(
        runner.mutate(ToolName.CREATE_PROJECT, "close-race", {"x": 1}, prepare)
    )
    await reserve_started.wait()
    started = time.monotonic()
    await runner.shutdown()
    elapsed = time.monotonic() - started
    assert elapsed < 0.3
    allow_reserve.set()
    result = await request
    assert result.error.code is ErrorCode.OPERATION_IN_PROGRESS
    assert result.error.retryable
    assert api.posts == 0
    assert (await db.lookup("fake-orchestrator", "close-race"))["status"] == "unknown"
    await db.close()


@pytest.mark.anyio
async def test_shutdown_deadline_with_external_sqlite_write_lock(tmp_path, monkeypatch):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    runner.shutdown_timeout = 0.1
    blocker = sqlite3.connect(db.path, timeout=0)
    blocker.execute("BEGIN IMMEDIATE")
    reserve_started = asyncio.Event()
    original_reserve = db.reserve

    async def observed_reserve(*args, **kwargs):
        reserve_started.set()
        return await original_reserve(*args, **kwargs)

    monkeypatch.setattr(db, "reserve", observed_reserve)

    async def prepare(identity, ref):
        return build_plan(api)

    request = asyncio.create_task(
        runner.mutate(ToolName.CREATE_PROJECT, "sqlite-shutdown-lock", {"x": 1}, prepare)
    )
    await reserve_started.wait()
    started = time.monotonic()
    await runner.shutdown()
    elapsed = time.monotonic() - started
    blocker.rollback()
    blocker.close()
    with pytest.raises(asyncio.CancelledError):
        await request
    row = await db.lookup("fake-orchestrator", "sqlite-shutdown-lock")
    assert elapsed < 0.3
    assert api.posts == 0
    assert row is None or row["status"] == "pending"
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("failed_state", ["written", "succeeded"])
async def test_result_persistence_step_failure_returns_known_pending_entity(
    tmp_path, monkeypatch, failed_state
):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    original_set_step = db.set_step

    async def fail_state(identity, op_id, name, status, *args, **kwargs):
        if status == failed_state:
            raise OSError("database unavailable")
        await original_set_step(identity, op_id, name, status, *args, **kwargs)

    monkeypatch.setattr(db, "set_step", fail_state)

    async def prepare(identity, ref):
        return build_plan(api)

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, f"set-step-{failed_state}", {"x": 1}, prepare
    )
    assert result.ok
    assert result.entity_id == 301
    assert result.verification is Verification.PENDING
    assert api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("marker_mode", ["not_committed", "committed", "unreadable"])
async def test_attempt_marker_failure_uses_durable_state(tmp_path, monkeypatch, marker_mode):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    original_set_step = db.set_step
    failed_once = False

    async def fail_marker(identity, op_id, name, status, *args, **kwargs):
        nonlocal failed_once
        if status == "attempting" and not failed_once:
            failed_once = True
            if marker_mode == "committed":
                await original_set_step(identity, op_id, name, status, *args, **kwargs)
            raise sqlite3.OperationalError("synthetic marker write result")
        await original_set_step(identity, op_id, name, status, *args, **kwargs)

    monkeypatch.setattr(db, "set_step", fail_marker)
    if marker_mode == "unreadable":

        async def unreadable_step_status(*_args, **_kwargs):
            raise sqlite3.OperationalError("synthetic history read failure")

        monkeypatch.setattr(db, "step_status", unreadable_step_status)
    operation_id = f"marker-failure-{marker_mode}"

    async def prepare(identity, ref):
        return build_plan(api)

    first = await runner.mutate(ToolName.CREATE_PROJECT, operation_id, {"x": 1}, prepare)
    assert first.error is not None
    assert api.posts == 0

    if marker_mode != "not_committed":
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert first.error.retryable is False
        if marker_mode == "committed":
            second = await runner.mutate(ToolName.CREATE_PROJECT, operation_id, {"x": 1}, prepare)
            assert second.error is not None
            assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert api.posts == 0
    else:
        assert first.error.code is ErrorCode.INTERNAL
        assert first.error.retryable is True
        assert "same operation ID" in first.error.message
        monkeypatch.setattr(db, "set_step", original_set_step)
        second = await runner.mutate(ToolName.CREATE_PROJECT, operation_id, {"x": 1}, prepare)
        assert second.ok
        assert api.posts == 1

    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_failure_warning_survives_a_full_warning_list(tmp_path, monkeypatch):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    warning_values = tuple(f"prior-warning-{index}" for index in range(10))
    writes = 0

    async def fail_audit_finish(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic audit finish failure")

    async def write_sequence(endpoint, body):
        nonlocal writes
        writes += 1
        if writes == 1:
            return WriteResult(301, 1)
        raise UpstreamUncertain()

    async def verify_first(write_result):
        return VerifiedEntity(
            write_result.insert_id or 301,
            {"project_id": write_result.insert_id or 301},
            warnings=warning_values,
        )

    async def verify_second(write_result):
        return VerifiedEntity(write_result.insert_id or 302, {"project_id": 302})

    first = Step(
        "first",
        next(iter(WriteEndpoint)),
        {"client_id": 0, "project_id": 301},
        verify_first,
        lambda: asyncio.sleep(0, result=None),
    )
    second = Step(
        "second",
        next(iter(WriteEndpoint)),
        {"client_id": 0, "project_id": 302},
        verify_second,
        lambda: asyncio.sleep(0, result=None),
    )
    monkeypatch.setattr(db, "finish_audit", fail_audit_finish)
    monkeypatch.setattr(api, "write", write_sequence)
    result = await runner.mutate(
        ToolName.COMPLETE_TASK,
        "full-warning-audit-failure",
        {"x": 1},
        lambda identity, ref: asyncio.sleep(0, result=Plan("task", Scope(0), [first, second])),
    )

    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert len(result.warnings) == 10
    assert WARNING_AUDIT_FAILED in result.warnings
    assert writes == 2
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_complete_reserved_base_exception_becomes_unknown_result(tmp_path, monkeypatch):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(runner, "_complete_reserved", cancelled)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        "base-exception-reserved",
        {"x": 1},
        lambda identity, ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unknown_error_includes_last_known_entity_id(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    second_step = build_step(api, "complete")

    async def fail_second(endpoint, body):
        api.posts += 1
        if body.get("step") == "complete":
            raise UpstreamUncertain()
        return WriteResult(777, 1)

    api.write = fail_second

    async def prepare(identity, ref):
        first = build_step(api, "evidence")
        second = Step(
            second_step.name,
            second_step.endpoint,
            {"step": "complete"},
            second_step.verify,
            second_step.reconcile,
        )
        return Plan("task", Scope(0), [first, second])

    result = await runner.mutate(ToolName.COMPLETE_TASK, "known-id-unknown", {"x": 1}, prepare)
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert "Known entity ID: 777" in result.error.message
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
    assert first.ok and first.verification is Verification.PENDING and first.entity_id == 301
    assert (await db.lookup("fake-orchestrator", "persist-op-001"))["status"] == "unknown"
    second = await runner.mutate(ToolName.CREATE_PROJECT, "persist-op-001", {"x": 1}, prepare)
    assert second.ok and api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_last_written_entity_does_not_invent_id_zero(tmp_path):
    runner, db = await make_runner(tmp_path, API())
    from miautrix_itflow_mcp.runner import _unknown_after

    await db.reserve(
        "fake-orchestrator",
        "zero-id",
        "create_project",
        "hash",
        {"client_id": 0, "project_id": None, "ticket_id": None},
        {
            "identity": "fake-orchestrator",
            "tool": "create_project",
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_step("fake-orchestrator", "zero-id", "create", "written", 0, {})
    error = await _unknown_after(
        db, runner.identities.current(), runner.policy, ToolName.CREATE_PROJECT, "zero-id"
    )
    assert "Known entity ID" not in error.message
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
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert "Do not retry with a new operation ID" in result.error.message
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
async def test_attempted_replay_deadline_covers_reservation_and_stops_before_post(
    tmp_path, monkeypatch
):
    import miautrix_itflow_mcp.runner as runner_module

    monkeypatch.setattr(runner_module, "_ATTEMPTED_REPLAY_TIMEOUT_SECONDS", 0.05)
    runner, db, api, payload = await _unknown_operation(tmp_path, "replay-reserve-timeout-001")
    original_reserve = db.reserve

    async def slow_reserve(*args, **kwargs):
        await asyncio.sleep(0.1)
        return await original_reserve(*args, **kwargs)

    monkeypatch.setattr(db, "reserve", slow_reserve)
    posts_before = api.posts
    started = time.monotonic()
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        "replay-reserve-timeout-001",
        payload,
        lambda _identity, _ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert time.monotonic() - started < 0.5
    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    await asyncio.sleep(0.15)
    assert api.posts == posts_before
    row = await db.lookup("fake-orchestrator", "replay-reserve-timeout-001")
    assert row is not None and row["status"] == "unknown"
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("owned_audit_first", [False, True])
async def test_reservation_refusal_and_deadline_share_one_audit_row(
    tmp_path, monkeypatch, owned_audit_first
):
    import miautrix_itflow_mcp.runner as runner_module

    monkeypatch.setattr(runner_module, "_ATTEMPTED_REPLAY_TIMEOUT_SECONDS", 0.05)
    runner, db, api, payload = await _unknown_operation(tmp_path, f"busy-audit-{owned_audit_first}")
    operation_id = f"busy-audit-{owned_audit_first}"
    before = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT count(*) FROM audit WHERE operation_id=?", (operation_id,)
        ).fetchone()[0]
    )

    async def busy_reservation(*_args, **_kwargs):
        if not owned_audit_first:
            await asyncio.sleep(0.1)
        return "busy", {"status": "pending"}, None

    monkeypatch.setattr(db, "reserve", busy_reservation)
    if owned_audit_first:
        original_complete = runner._reserve_and_complete

        async def audit_then_delay(*args, **kwargs):
            result = await original_complete(*args, **kwargs)
            await asyncio.sleep(0.1)
            return result

        monkeypatch.setattr(runner, "_reserve_and_complete", audit_then_delay)

    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        operation_id,
        payload,
        lambda _identity, _ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert not result.ok and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert WARNING_AUDIT_PENDING in result.warnings
    assert WARNING_AUDIT_FAILED not in result.warnings
    await asyncio.sleep(0.15)
    rows = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT count(*),count(DISTINCT audit_key) FROM audit WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
    )
    assert tuple(rows) == (before + 1, before + 1)
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_attempted_replay_deadline_covers_reconciliation(tmp_path, monkeypatch):
    import miautrix_itflow_mcp.runner as runner_module

    monkeypatch.setattr(runner_module, "_ATTEMPTED_REPLAY_TIMEOUT_SECONDS", 0.05)
    runner, db, api, payload = await _unknown_operation(tmp_path, "replay-reconcile-timeout-001")
    posts_before = api.posts

    async def prepare(_identity, _ref):
        step = build_step(api)

        async def reconcile():
            await asyncio.sleep(10)
            return None

        return build_plan(
            api,
            [Step(step.name, step.endpoint, step.body, step.verify, reconcile)],
        )

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "replay-reconcile-timeout-001", payload, prepare
    )
    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert api.posts == posts_before
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "crash_at",
    [
        "reserved",
        "attempting:step1",
        "post:step1",
        "written:step1",
        "verify:step1",
        "succeeded:step1",
        "attempting:step2",
        "post:step2",
        "written:step2",
        "verify:step2",
        "succeeded:step2",
    ],
)
async def test_subprocess_crash_matrix_never_reposts_and_resumes_safe_steps(tmp_path, crash_at):
    db_path = tmp_path / "crash-matrix.sqlite"
    marker = tmp_path / "side-effects.json"
    repo = REPO_ROOT
    environment = os.environ.copy()
    environment.update(
        CRASH_STAGE=crash_at,
        CRASH_DB=str(db_path),
        CRASH_MARKER=str(marker),
        PYTHONPATH=str(repo / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""),
    )
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CRASH_CHILD,
        cwd=repo,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await child.communicate()
    assert child.returncode == 87, stderr.decode(errors="replace")

    db = Database(db_path)
    await db.start()

    class MarkerAPI(API):
        async def write(self, endpoint, body):
            counts = json.loads(marker.read_text()) if marker.exists() else {}
            name = body["step"]
            counts[name] = counts.get(name, 0) + 1
            marker.write_text(json.dumps(counts))
            return WriteResult(100 + int(name[-1]), 1)

    api = MarkerAPI()
    resumed_steps = []
    for index in (1, 2):
        name = f"step{index}"

        async def verify(write_result, index=index):
            return VerifiedEntity(100 + index, {"id": 100 + index})

        async def reconcile(name=name, index=index):
            counts = json.loads(marker.read_text()) if marker.exists() else {}
            return VerifiedEntity(100 + index, {"id": 100 + index}) if counts.get(name) else None

        resumed_steps.append(
            Step(name, next(iter(WriteEndpoint)), {"step": name}, verify, reconcile)
        )
    plan = Plan("project", Scope(0), resumed_steps)

    class MatrixIdentities:
        def current(self):
            return Identity("matrix", Role.ORCHESTRATOR, frozenset({0}))

    runner = OperationRunner(MatrixIdentities(), Policy(), api, db)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "matrix-operation", {"v": 1}, lambda identity, ref: _plan(plan)
    )
    should_finish = crash_at not in {"attempting:step1", "attempting:step2"}
    assert result.ok is should_finish
    counts = json.loads(marker.read_text()) if marker.exists() else {}
    assert all(value <= 1 for value in counts.values())
    if crash_at == "succeeded:step1":
        assert counts == {"step1": 1, "step2": 1}
    await runner.shutdown()
    await db.close()


async def _plan(plan):
    return plan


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
async def test_precheck_refusal_reports_failed_audit_persistence(tmp_path, monkeypatch):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def failing_audit(**_fields):
        raise sqlite3.OperationalError("synthetic locked database")

    monkeypatch.setattr(db, "audit_call", failing_audit)

    async def prepare(identity, ref):
        async def precheck():
            raise AppError(ErrorCode.INVALID_INPUT, "Synthetic precheck refusal.")

        return build_plan(api, precheck=precheck)

    result = await runner.mutate(ToolName.CREATE_PROJECT, "precheck-audit-fail", {"v": 1}, prepare)
    assert not result.ok
    assert result.error.code is ErrorCode.INTERNAL
    assert "audit record could not be saved" in result.error.message
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("failure_path", ["payload", "prepare", "reservation"])
async def test_remaining_refusals_report_failed_audit_persistence(
    tmp_path, monkeypatch, failure_path
):
    api = API()
    runner, db = await make_runner(tmp_path, api)

    async def failing_audit(**_fields):
        raise sqlite3.OperationalError("synthetic locked database")

    monkeypatch.setattr(db, "audit_call", failing_audit)
    payload = {"v": 1}

    async def prepare(identity, ref):
        if failure_path == "prepare":
            raise RuntimeError("synthetic private exception")
        return build_plan(api)

    if failure_path == "payload":
        payload = {"invalid": object()}
    elif failure_path == "reservation":

        async def busy_reservation(*_args, **_kwargs):
            return "busy", {"status": "pending"}, None

        monkeypatch.setattr(db, "reserve", busy_reservation)

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, f"audit-refusal-{failure_path}", payload, prepare
    )
    assert not result.ok and result.error.code is ErrorCode.INTERNAL
    assert "audit record could not be saved" in result.error.message
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_uncertain_write_keeps_outcome_when_final_audit_update_fails(tmp_path, monkeypatch):
    api = API(fail_write=UpstreamUncertain())
    runner, db = await make_runner(tmp_path, api)

    async def failing_finish(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic locked database")

    monkeypatch.setattr(db, "finish_audit", failing_finish)
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        "uncertain-audit-fail",
        {"v": 1},
        lambda identity, ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert not result.ok and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert any("audit record could not be saved" in warning.lower() for warning in result.warnings)
    assert api.posts == 1
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_refusal_retries_with_one_stable_row(tmp_path, monkeypatch):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    original_audit_call = db.audit_call
    calls = 0

    async def ambiguous_first_commit(**fields):
        nonlocal calls
        calls += 1
        await original_audit_call(**fields)
        if calls == 1:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "audit_call", ambiguous_first_commit)
    saved = await runner.audit_refusal(
        Identities().current(),
        ToolName.GET_TICKET,
        AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments."),
        time.monotonic(),
    )
    assert saved is True and calls == 2
    row = await asyncio.to_thread(
        lambda: db._connection.execute(
            "SELECT count(*),count(DISTINCT audit_key) FROM audit"
        ).fetchone()
    )
    assert tuple(row) == (1, 1)
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_refusal_fails_after_bounded_retries_without_logging_details(
    tmp_path, monkeypatch, caplog
):
    runner, db = await make_runner(tmp_path, API())
    calls = 0

    async def failing_audit(**_fields):
        nonlocal calls
        calls += 1
        raise OSError("private note body")

    monkeypatch.setattr(db, "audit_call", failing_audit)
    with caplog.at_level(logging.ERROR):
        saved = await runner.audit_refusal(
            Identities().current(),
            ToolName.GET_TICKET,
            AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments."),
            time.monotonic(),
        )
    assert saved is False and calls == 3
    # 1.12 replaced the prose message with a named event and structured fields. The intent
    # of this test is unchanged: the failure is logged, and the upstream exception text --
    # which can quote a ticket back -- is not.
    assert "audit.persist_failed" in caplog.text
    assert "private note body" not in caplog.text
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_audit_refusal_retries_after_external_write_lock_exceeds_busy_timeout(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    external = sqlite3.connect(db.path, check_same_thread=False, isolation_level=None)
    external.execute("BEGIN IMMEDIATE")

    def release_lock() -> None:
        external.execute("ROLLBACK")
        external.close()

    timer = threading.Timer(5.15, release_lock)
    timer.start()
    started = time.monotonic()
    saved = await runner.audit_refusal(
        Identities().current(),
        ToolName.GET_TICKET,
        AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments."),
        started,
    )
    elapsed = time.monotonic() - started
    timer.join(timeout=1)
    assert saved is True
    assert 5.0 <= elapsed < 7.0
    count = await asyncio.to_thread(
        lambda: db._connection.execute("SELECT count(*) FROM audit").fetchone()[0]
    )
    assert count == 1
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
async def test_A12_read_single_scope_and_listing_filter_are_runner_enforced(tmp_path):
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


@pytest.mark.anyio
async def test_listing_output_is_identical_whether_or_not_a_hidden_row_exists(tmp_path):
    """ERR-049: the silence is the privacy guarantee, not an oversight.

    A listing may not hint that the scope filter removed anything, not even by a
    warning: an out-of-scope row must leave the response byte-identical. The
    caller diagnoses an empty listing with its own scope, from ``itflow_health``.
    """
    runner, db = await make_runner(tmp_path, API())
    visible_only = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(
            ReadOutcome.listing("projects", [ScopedItem(Scope(0), {"id": 1})])
        ),
    )
    with_hidden = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(
            ReadOutcome.listing(
                "projects",
                [ScopedItem(Scope(0), {"id": 1}), ScopedItem(Scope(9), {"id": 2})],
            )
        ),
    )
    assert visible_only.model_dump_json() == with_hidden.model_dump_json()

    all_hidden = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(
            ReadOutcome.listing("projects", [ScopedItem(Scope(9), {"id": 2})])
        ),
    )
    nothing_at_all = await runner.read(
        ToolName.LIST_PROJECTS,
        lambda identity: _outcome(ReadOutcome.listing("projects", [])),
    )
    assert all_hidden.model_dump_json() == nothing_at_all.model_dump_json()
    assert all_hidden.data == {"items": []} and not all_hidden.warnings
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_per_identity_call_limit_refuses_ninth_concurrent_call(tmp_path):
    runner, db = await make_runner(tmp_path, API())
    entered = 0
    all_entered = asyncio.Event()
    release = asyncio.Event()

    async def call(_identity):
        nonlocal entered
        entered += 1
        if entered == 8:
            all_entered.set()
        await release.wait()
        return ReadOutcome.single("ticket", 1, {"ticket_id": 1}, Scope(0))

    tasks = [asyncio.create_task(runner.read(ToolName.GET_TICKET, call)) for _ in range(8)]
    await asyncio.wait_for(all_entered.wait(), timeout=2)
    refused = await runner.read(ToolName.GET_TICKET, call)
    assert refused.error is not None and refused.error.code is ErrorCode.RATE_LIMITED
    assert entered == 8
    release.set()
    results = await asyncio.gather(*tasks)
    assert all(result.ok for result in results)
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_per_identity_minute_limit_refuses_the_121st_call(tmp_path):
    runner, db = await make_runner(tmp_path, API())
    calls = 0

    async def call(_identity):
        nonlocal calls
        calls += 1
        return ReadOutcome.single("ticket", 1, {"ticket_id": 1}, Scope(0))

    for _ in range(120):
        assert (await runner.read(ToolName.GET_TICKET, call)).ok
    refused = await runner.read(ToolName.GET_TICKET, call)
    assert refused.error is not None and refused.error.code is ErrorCode.RATE_LIMITED
    assert calls == 120
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_expired_success_replays_id_and_warning_without_prepare_or_post(tmp_path):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    payload = {"project_name": "x"}
    payload_hash = _payload_hash(ToolName.CREATE_PROJECT, payload)
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    audit = {
        "identity": "fake-orchestrator",
        "tool": ToolName.CREATE_PROJECT.value,
        "operation_id": "expired-replay-001",
        "payload_hash": payload_hash,
        "outcome": "pending",
        "duration_ms": 0,
    }
    await db.reserve(
        "fake-orchestrator",
        "expired-replay-001",
        ToolName.CREATE_PROJECT.value,
        payload_hash,
        scope,
        audit,
    )
    await db.set_status(
        "fake-orchestrator",
        "expired-replay-001",
        "succeeded",
        entity_type="project",
        entity_id=456,
        result_json=None,
        verification="verified",
    )

    async def impossible_prepare(_identity, _ref):
        raise AssertionError("replay must not prepare again")

    replay = await runner.mutate(
        ToolName.CREATE_PROJECT, "expired-replay-001", payload, impossible_prepare
    )
    assert replay.ok and replay.entity_id == 456
    assert WARNING_EXPIRED in replay.warnings
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


async def _unknown_operation(tmp_path, operation_id):
    api = API(fail_write=UpstreamUncertain())
    runner, db = await make_runner(tmp_path, api)
    payload = {"name": "x"}
    result = await runner.mutate(
        ToolName.CREATE_PROJECT,
        operation_id,
        payload,
        lambda _identity, _ref: asyncio.sleep(0, result=build_plan(api)),
    )
    assert not result.ok and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    return runner, db, api, payload


@pytest.mark.anyio
async def test_attempted_replay_read_timeout_is_nonretryable_unknown(tmp_path, monkeypatch):
    import miautrix_itflow_mcp.runner as runner_module

    monkeypatch.setattr(runner_module, "_ATTEMPTED_REPLAY_TIMEOUT_SECONDS", 0.05)
    runner, db, api, payload = await _unknown_operation(tmp_path, "replay-read-timeout-001")
    posts_before = api.posts

    async def hanging_read(_endpoint, _params=None):
        await asyncio.Event().wait()

    api.read = hanging_read

    async def prepare(_identity, _ref):
        await api.read(None)
        return build_plan(api)

    started = time.monotonic()
    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "replay-read-timeout-001", payload, prepare
    )
    elapsed = time.monotonic() - started
    assert not result.ok and result.error is not None
    assert result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert "Do not retry with a new operation ID" in result.error.message
    assert elapsed < 0.5
    assert api.posts == posts_before
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_attempted_replay_prepare_invalid_input_becomes_unknown(tmp_path):
    runner, db, api, payload = await _unknown_operation(tmp_path, "replay-invalid-001")

    async def prepare(_identity, _ref):
        raise AppError(ErrorCode.INVALID_INPUT, "The current state differs.")

    posts_before = api.posts
    result = await runner.mutate(ToolName.CREATE_PROJECT, "replay-invalid-001", payload, prepare)
    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert api.posts == posts_before
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_attempted_replay_probe_timeout_becomes_unknown(tmp_path, monkeypatch):
    import miautrix_itflow_mcp.runner as runner_module

    monkeypatch.setattr(runner_module, "_ATTEMPTED_REPLAY_TIMEOUT_SECONDS", 0.05)
    runner, db, api, payload = await _unknown_operation(tmp_path, "replay-probe-timeout-001")

    async def probe(_identity, _ref):
        await asyncio.sleep(10)
        return build_plan(api)

    posts_before = api.posts
    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "replay-probe-timeout-001", payload, probe
    )
    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.error.retryable is False
    assert api.posts == posts_before
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "entity_type"),
    [
        (ToolName.CREATE_PROJECT, "project"),
        (ToolName.CREATE_DOCUMENT, "document"),
    ],
)
async def test_scope_denied_attempted_replay_never_discloses_stored_entity(
    tmp_path, tool, entity_type
):
    api = API()
    runner, db = await make_runner(tmp_path, api)
    operation_id = f"scope-denied-{entity_type}"
    payload = {"name": entity_type}
    digest = _payload_hash(tool, payload)
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    audit = {
        "identity": "fake-orchestrator",
        "tool": tool.value,
        "operation_id": operation_id,
        "payload_hash": digest,
        "outcome": "pending",
        "duration_ms": 0,
    }
    await db.reserve("fake-orchestrator", operation_id, tool.value, digest, scope, audit)
    await db.set_step("fake-orchestrator", operation_id, "create", "written", 987, {})
    await db.set_status("fake-orchestrator", operation_id, "unknown")

    class DeniedPolicy(Policy):
        def authorize_scope(self, identity, current_tool, current_scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")

    runner.policy = DeniedPolicy()
    result = await runner.mutate(
        tool,
        operation_id,
        payload,
        lambda _identity, _ref: asyncio.sleep(
            0, result=Plan(entity_type, Scope(0), [build_step(api)])
        ),
    )
    assert result.error is not None and result.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert result.entity_id is None
    assert "987" not in result.error.message
    assert api.posts == 0
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unknown_reservation_without_attempt_repeats_precheck_and_can_continue(tmp_path):
    api = API()
    api.release.set()
    runner, db = await make_runner(tmp_path, api)
    operation_id = "reservation-before-attempt"
    payload = {"name": "x"}
    digest = _payload_hash(ToolName.CREATE_PROJECT, payload)
    scope = {"client_id": 0, "project_id": None, "ticket_id": None}
    await db.reserve(
        "fake-orchestrator",
        operation_id,
        ToolName.CREATE_PROJECT.value,
        digest,
        scope,
        {
            "identity": "fake-orchestrator",
            "tool": ToolName.CREATE_PROJECT.value,
            "operation_id": operation_id,
            "payload_hash": digest,
            "outcome": "pending",
            "duration_ms": 0,
        },
    )
    await db.set_status("fake-orchestrator", operation_id, "unknown")
    checks = 0

    async def first_precheck():
        nonlocal checks
        checks += 1
        if checks == 1:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True)

    async def prepare(_identity, _ref):
        return build_plan(api, precheck=first_precheck)

    first = await runner.mutate(ToolName.CREATE_PROJECT, operation_id, payload, prepare)
    assert first.error is not None and first.error.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert first.error.retryable is True
    assert api.posts == 0
    second = await runner.mutate(ToolName.CREATE_PROJECT, operation_id, payload, prepare)
    assert second.ok and api.posts == 1 and checks == 2
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_first_call_prepare_timeout_keeps_its_retryable_error(tmp_path):
    runner, db = await make_runner(tmp_path, API())

    async def prepare(_identity, _ref):
        raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "ITFlow is unavailable.", True)

    result = await runner.mutate(
        ToolName.CREATE_PROJECT, "first-read-timeout-001", {"name": "x"}, prepare
    )
    assert result.error is not None
    assert result.error.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert result.error.retryable is True
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_rate_window_boundary_and_replay_deadline_constants_are_pinned(tmp_path, monkeypatch):
    import miautrix_itflow_mcp.runner as runner_module

    assert runner_module._IDENTITY_RATE_WINDOW_SECONDS == 60.0
    assert runner_module._ATTEMPTED_REPLAY_TIMEOUT_SECONDS == 20.0
    runner, db = await make_runner(tmp_path, API())
    identity = Identities().current()
    runner._identity_starts[identity.name] = deque([0.0] * 120)

    monkeypatch.setattr(runner_module.time, "monotonic", lambda: 59.999)
    with pytest.raises(AppError) as caught:
        runner._admit_identity(identity)
    assert caught.value.code is ErrorCode.RATE_LIMITED

    monkeypatch.setattr(runner_module.time, "monotonic", lambda: 60.0)
    runner._admit_identity(identity)
    runner._release_identity(identity)
    await runner.shutdown()
    await db.close()


async def _outcome(value):
    return value


@pytest.mark.anyio
async def test_a_read_leaves_the_operation_link_empty_instead_of_inventing_one(tmp_path):
    """I13: the column names what it holds, and a read belongs to no operation.

    It used to store ``op_id or uuid4()``, so every read carried a fresh random value
    that correlated nothing -- a link-shaped field that linked nothing. A mutation's
    value is the operation id, which is a real link: every attempt and every idempotent
    replay of one operation shares it.
    """
    api = API()
    runner, db = await make_runner(tmp_path, api)
    try:
        read = await runner.read(ToolName.GET_TICKET, lambda identity: _outcome(None))
        assert read.ok or read.error is not None
        rows = await asyncio.to_thread(
            lambda: db._connection.execute(
                "SELECT tool,operation_id,correlation_id FROM audit ORDER BY id"
            ).fetchall()
        )
        assert rows, "the read was not audited at all"
        for tool, operation_id, correlation_id in rows:
            assert correlation_id == operation_id, tool
            assert correlation_id is None, "a read invented an operation link"
    finally:
        await runner.shutdown()
        await db.close()
