"""Warnings and unconfirmed fields: the runner keeps them, never loses or invents them."""

from __future__ import annotations

import pytest

from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.errors import AppError, ErrorCode, UpstreamRejected, UpstreamUncertain
from miautrix_itflow_mcp.models import (
    MAX_WARNING_LENGTH,
    MAX_WARNINGS,
    Identity,
    Role,
    Scope,
    ToolName,
    Verification,
)
from miautrix_itflow_mcp.ports import Plan, ReadOutcome, ScopedItem, Step, VerifiedEntity
from miautrix_itflow_mcp.runner import WARNING_UNREAD, WARNING_UNRECORDED, OperationRunner
from miautrix_itflow_mcp.storage import Database

TOOL = ToolName.COMPLETE_TASK
PAYLOAD = {"x": 1}
W_ASSIGNED = "assigned_to: ITFlow stored a different value."
W_NAME = "name: ITFlow stored a different value."
W_INFO = "The owner approves in the ITFlow UI; ITFlow sends no notice."


class IDs:
    def current(self):
        return Identity("warn-identity", Role.ORCHESTRATOR, frozenset({0}))


class Policy:
    def authorize_tool(self, identity, tool):
        return None

    def authorize_scope(self, identity, tool, scope):
        return None

    def allows(self, identity, scope):
        return True


class API:
    def __init__(self, failures=()):
        self.posts = 0
        self.failures = list(failures)

    async def write(self, endpoint, body):
        self.posts += 1
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        from miautrix_itflow_mcp.ports import WriteResult

        return WriteResult(body["id"], 1)


def step(name, entity_id, *, verified=True, warnings=(), data=None, raises=False, reconciled=None):
    async def verify(written):
        if raises:
            raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Read failed.", True)
        return VerifiedEntity(entity_id, data or {"id": entity_id}, verified, tuple(warnings))

    async def reconcile():
        return reconciled

    return Step(name, next(iter(WriteEndpoint)), {"id": entity_id}, verify, reconcile)


class Prepared:
    """A ``prepare`` that counts calls, so replays can be shown not to call it."""

    def __init__(self, plan):
        self.plan = plan
        self.calls = 0

    async def __call__(self, identity, ref):
        self.calls += 1
        return self.plan


async def start(tmp_path, api):
    db = Database(tmp_path / "warn.sqlite")
    await db.start()
    return OperationRunner(IDs(), Policy(), api, db), db


async def stop(runner, db):
    await runner.shutdown()
    await db.close()


def plan_of(*steps):
    return Plan("task", Scope(0), list(steps))


def dump(result):
    return result.model_dump(mode="json")


@pytest.mark.anyio
async def test_unverified_step_is_pending_with_real_data_and_warnings(tmp_path):
    api = API()
    runner, db = await start(tmp_path, api)
    prepare = Prepared(
        plan_of(step("s", 5, verified=False, warnings=(W_ASSIGNED,), data={"assigned_to": 0}))
    )
    result = await runner.mutate(TOOL, "warn-op-0001", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.PENDING
    assert result.data == {"assigned_to": 0} and result.warnings == (W_ASSIGNED,)
    assert api.posts == 1
    again = await runner.mutate(TOOL, "warn-op-0001", PAYLOAD, prepare)
    assert dump(again) == dump(result) and api.posts == 1 and prepare.calls == 1
    await stop(runner, db)


@pytest.mark.anyio
async def test_replay_after_restart_is_identical(tmp_path):
    api = API()
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("s", 5, verified=False, warnings=(W_ASSIGNED, W_NAME))))
    first = await runner.mutate(TOOL, "warn-op-0002", PAYLOAD, prepare)
    await stop(runner, db)

    runner2, db2 = await start(tmp_path, api)
    second = await runner2.mutate(TOOL, "warn-op-0002", PAYLOAD, prepare)
    assert dump(second) == dump(first)
    assert second.warnings == (W_ASSIGNED, W_NAME)
    assert api.posts == 1 and prepare.calls == 1
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_verify_raising_gives_pending_and_fixed_warning(tmp_path):
    api = API()
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("s", 5, raises=True)))
    result = await runner.mutate(TOOL, "warn-op-0003", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.PENDING
    assert result.entity_id == 5 and result.warnings == (WARNING_UNREAD,)
    assert WARNING_UNREAD == "The write was accepted but could not be re-read; check it in ITFlow."
    await stop(runner, db)
    runner2, db2 = await start(tmp_path, api)
    assert dump(await runner2.mutate(TOOL, "warn-op-0003", PAYLOAD, prepare)) == dump(result)
    assert api.posts == 1
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_informative_warning_with_verified_true_stays_verified(tmp_path):
    api = API()
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("s", 5, warnings=(W_INFO,))))
    result = await runner.mutate(TOOL, "warn-op-0004", PAYLOAD, prepare)
    assert result.verification is Verification.VERIFIED and result.warnings == (W_INFO,)
    assert dump(await runner.mutate(TOOL, "warn-op-0004", PAYLOAD, prepare)) == dump(result)
    await stop(runner, db)


@pytest.mark.anyio
async def test_clean_write_has_no_warnings(tmp_path):
    runner, db = await start(tmp_path, API())
    result = await runner.mutate(TOOL, "warn-op-0005", PAYLOAD, Prepared(plan_of(step("s", 5))))
    assert result.verification is Verification.VERIFIED and result.warnings == ()
    await stop(runner, db)


@pytest.mark.anyio
async def test_multi_step_warnings_keep_order_without_repeats(tmp_path):
    runner, db = await start(tmp_path, API())
    prepare = Prepared(
        plan_of(
            step("a", 5, warnings=(W_INFO, W_ASSIGNED)),
            step("b", 6, warnings=(W_ASSIGNED, W_NAME)),
        )
    )
    result = await runner.mutate(TOOL, "warn-op-0006", PAYLOAD, prepare)
    assert result.warnings == (W_INFO, W_ASSIGNED, W_NAME)
    assert result.entity_id == 6 and result.verification is Verification.VERIFIED
    await stop(runner, db)


@pytest.mark.anyio
@pytest.mark.parametrize("unverified", ["first", "last"])
async def test_one_unverified_step_makes_the_result_pending(tmp_path, unverified):
    runner, db = await start(tmp_path, API())
    prepare = Prepared(
        plan_of(
            step("a", 5, verified=unverified != "first", warnings=(W_ASSIGNED,)),
            step("b", 6, verified=unverified != "last", warnings=(W_NAME,)),
        )
    )
    result = await runner.mutate(TOOL, "warn-op-0007", PAYLOAD, prepare)
    assert result.verification is Verification.PENDING
    assert result.warnings == (W_ASSIGNED, W_NAME)
    await stop(runner, db)


@pytest.mark.anyio
async def test_retry_reuses_stored_unverified_step_with_its_warnings(tmp_path):
    api = API(failures=[None, UpstreamRejected(ErrorCode.RATE_LIMITED, "slow", True)])
    runner, db = await start(tmp_path, api)
    prepare = Prepared(
        plan_of(
            step("a", 5, verified=False, warnings=(W_ASSIGNED,)),
            step("b", 6, warnings=(W_NAME,)),
        )
    )
    failed = await runner.mutate(TOOL, "warn-op-0008", PAYLOAD, prepare)
    assert not failed.ok and failed.warnings == (W_ASSIGNED,)
    await stop(runner, db)

    runner2, db2 = await start(tmp_path, api)
    done = await runner2.mutate(TOOL, "warn-op-0008", PAYLOAD, prepare)
    assert done.ok and api.posts == 3  # a once, b rejected then sent
    assert done.verification is Verification.PENDING
    assert done.warnings == (W_ASSIGNED, W_NAME)
    assert dump(await runner2.mutate(TOOL, "warn-op-0008", PAYLOAD, prepare)) == dump(done)
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_definitive_failure_carries_and_replays_earlier_warnings(tmp_path):
    api = API(failures=[None, UpstreamRejected(ErrorCode.UPSTREAM_REJECTED, "no", False)])
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("a", 5, warnings=(W_INFO,)), step("b", 6)))
    failed = await runner.mutate(TOOL, "warn-op-0009", PAYLOAD, prepare)
    assert not failed.ok and failed.warnings == (W_INFO,)
    await stop(runner, db)
    runner2, db2 = await start(tmp_path, api)
    replay = await runner2.mutate(TOOL, "warn-op-0009", PAYLOAD, prepare)
    assert dump(replay) == dump(failed) and api.posts == 2
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_failure_without_warnings_has_none(tmp_path):
    api = API(failures=[UpstreamRejected(ErrorCode.UPSTREAM_REJECTED, "no", False)])
    runner, db = await start(tmp_path, api)
    failed = await runner.mutate(TOOL, "warn-op-0010", PAYLOAD, Prepared(plan_of(step("a", 5))))
    assert not failed.ok and failed.warnings == ()
    await stop(runner, db)


@pytest.mark.anyio
async def test_reconciled_unverified_write_is_pending_and_never_reposted(tmp_path):
    found = VerifiedEntity(5, {"id": 5}, False, (W_ASSIGNED,))
    api = API(failures=[UpstreamUncertain("cut")])
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("a", 5, reconciled=found)))
    unknown = await runner.mutate(TOOL, "warn-op-0011", PAYLOAD, prepare)
    assert not unknown.ok and unknown.error.code is ErrorCode.OUTCOME_UNKNOWN
    result = await runner.mutate(TOOL, "warn-op-0011", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.PENDING
    assert result.warnings == (W_ASSIGNED,) and api.posts == 1
    await stop(runner, db)
    runner2, db2 = await start(tmp_path, api)
    assert dump(await runner2.mutate(TOOL, "warn-op-0011", PAYLOAD, prepare)) == dump(result)
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_reconciled_verified_write_keeps_informative_warnings(tmp_path):
    found = VerifiedEntity(5, {"id": 5}, True, (W_INFO,))
    api = API(failures=[UpstreamUncertain("cut")])
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("a", 5, reconciled=found)))
    await runner.mutate(TOOL, "warn-op-0012", PAYLOAD, prepare)
    result = await runner.mutate(TOOL, "warn-op-0012", PAYLOAD, prepare)
    assert result.verification is Verification.VERIFIED and result.warnings == (W_INFO,)
    await stop(runner, db)


@pytest.mark.anyio
async def test_reconciled_unverified_first_step_survives_into_a_later_retry(tmp_path):
    found = VerifiedEntity(5, {"id": 5}, False, (W_ASSIGNED,))
    api = API(failures=[UpstreamUncertain("cut"), None])
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("a", 5, reconciled=found), step("b", 6)))
    await runner.mutate(TOOL, "warn-op-0013", PAYLOAD, prepare)
    result = await runner.mutate(TOOL, "warn-op-0013", PAYLOAD, prepare)
    assert result.ok and result.entity_id == 6
    assert result.verification is Verification.PENDING and result.warnings == (W_ASSIGNED,)
    await stop(runner, db)


@pytest.mark.anyio
async def test_already_satisfied_keeps_warnings_and_ignores_verified_flag(tmp_path):
    api = API()
    runner, db = await start(tmp_path, api)
    satisfied = VerifiedEntity(5, {"id": 5}, False, (W_INFO,))
    prepare = Prepared(Plan("task", Scope(0), [], already_satisfied=satisfied))
    result = await runner.mutate(TOOL, "warn-op-0014", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.NOT_APPLICABLE
    assert result.warnings == (W_INFO,) and api.posts == 0
    await stop(runner, db)
    runner2, db2 = await start(tmp_path, api)
    assert dump(await runner2.mutate(TOOL, "warn-op-0014", PAYLOAD, prepare)) == dump(result)
    await stop(runner2, db2)


@pytest.mark.anyio
async def test_limits_dedup_truncation_and_blank_warnings(tmp_path):
    long_one = "x" * 500
    many = tuple(f"warning number {i}" for i in range(30))
    runner, db = await start(tmp_path, API())
    prepare = Prepared(plan_of(step("a", 5, warnings=(long_one, long_one, "  ", "", *many))))
    result = await runner.mutate(TOOL, "warn-op-0015", PAYLOAD, prepare)
    assert len(result.warnings) == MAX_WARNINGS == 10
    assert len(result.warnings[0]) == MAX_WARNING_LENGTH == 200
    assert result.warnings[0] == "x" * 197 + "..."
    assert result.warnings[1:] == many[:9]
    again = await runner.mutate(TOOL, "warn-op-0015", PAYLOAD, prepare)
    assert dump(again) == dump(result)
    await stop(runner, db)


@pytest.mark.anyio
async def test_limits_apply_across_steps(tmp_path):
    runner, db = await start(tmp_path, API())
    first = tuple(f"first {i}" for i in range(8))
    second = tuple(f"second {i}" for i in range(8))
    prepare = Prepared(plan_of(step("a", 5, warnings=first), step("b", 6, warnings=second)))
    result = await runner.mutate(TOOL, "warn-op-0016", PAYLOAD, prepare)
    assert result.warnings == (*first, "second 0", "second 1")
    await stop(runner, db)


@pytest.mark.anyio
async def test_warning_with_itflow_text_is_only_truncated_by_length(tmp_path):
    # Content is the responsibility of the tool; the runner limits length alone.
    text = "ITFlow said: " + "secret-looking text " * 30
    runner, db = await start(tmp_path, API())
    result = await runner.mutate(
        TOOL, "warn-op-0017", PAYLOAD, Prepared(plan_of(step("a", 5, warnings=(text,))))
    )
    assert result.warnings == (text[:197] + "...",)
    await stop(runner, db)


@pytest.mark.anyio
async def test_recording_failure_after_unverified_write_keeps_warnings(tmp_path):
    class FailingDB(Database):
        async def set_status(self, identity, op_id, status, **fields):
            if status == "succeeded":
                raise OSError("disk")
            await super().set_status(identity, op_id, status, **fields)

    db = FailingDB(tmp_path / "fail.sqlite")
    await db.start()
    api = API()
    runner = OperationRunner(IDs(), Policy(), api, db)
    prepare = Prepared(plan_of(step("a", 5, verified=False, warnings=(W_ASSIGNED,))))
    result = await runner.mutate(TOOL, "warn-op-0018", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.PENDING
    assert result.warnings == (W_ASSIGNED, WARNING_UNRECORDED)
    assert api.posts == 1
    await stop(runner, db)


@pytest.mark.anyio
async def test_replay_of_old_style_row_without_warnings_has_none(tmp_path):
    runner, db = await start(tmp_path, API())
    prepare = Prepared(plan_of(step("a", 5)))
    first = await runner.mutate(TOOL, "warn-op-0019", PAYLOAD, prepare)
    await db.set_status("warn-identity", "warn-op-0019", "succeeded", warnings_json="garbage")
    assert (await runner.mutate(TOOL, "warn-op-0019", PAYLOAD, prepare)).warnings == ()
    assert first.warnings == ()
    await stop(runner, db)


@pytest.mark.anyio
async def test_read_outcomes_pass_warnings_on(tmp_path):
    runner, db = await start(tmp_path, API())

    async def single(identity):
        return ReadOutcome.single("ticket", 3, {"id": 3}, Scope(0), warnings=("note a", "note a"))

    async def listing(identity):
        item = ScopedItem(Scope(0), {"id": 1})
        return ReadOutcome.listing("ticket_list", [item], warnings=("note b",))

    async def unscoped(identity):
        return ReadOutcome.unscoped("health", {"ok": True}, warnings=("note c",))

    async def plain(identity):
        return ReadOutcome.single("ticket", 3, {"id": 3}, Scope(0))

    assert (await runner.read(ToolName.GET_TICKET, single)).warnings == ("note a",)
    assert (await runner.read(ToolName.LIST_CLIENTS, listing)).warnings == ("note b",)
    assert (await runner.read(ToolName.ITFLOW_HEALTH, unscoped)).warnings == ("note c",)
    assert (await runner.read(ToolName.GET_TICKET, plain)).warnings == ()
    await stop(runner, db)


@pytest.mark.anyio
async def test_cancellation_after_confirmed_write_keeps_warnings(tmp_path):
    import asyncio

    class CancellingDB(Database):
        async def set_status(self, identity, op_id, status, **fields):
            if status == "succeeded":
                raise asyncio.CancelledError
            await super().set_status(identity, op_id, status, **fields)

    db = CancellingDB(tmp_path / "cancel.sqlite")
    await db.start()
    api = API()
    runner = OperationRunner(IDs(), Policy(), api, db)
    prepare = Prepared(plan_of(step("a", 5, verified=False, warnings=(W_ASSIGNED,))))
    result = await runner.mutate(TOOL, "warn-op-0020", PAYLOAD, prepare)
    assert result.ok and result.verification is Verification.PENDING
    assert result.warnings == (W_ASSIGNED, WARNING_UNRECORDED) and api.posts == 1
    await stop(runner, db)


@pytest.mark.anyio
async def test_stored_reconciled_unverified_step_is_reloaded_by_a_later_retry(tmp_path):
    found = VerifiedEntity(5, {"id": 5}, False, (W_ASSIGNED,))
    api = API(
        failures=[UpstreamUncertain("cut"), UpstreamRejected(ErrorCode.RATE_LIMITED, "x", True)]
    )
    runner, db = await start(tmp_path, api)
    prepare = Prepared(plan_of(step("a", 5, reconciled=found), step("b", 6)))
    await runner.mutate(TOOL, "warn-op-0021", PAYLOAD, prepare)  # a: unknown
    failed = await runner.mutate(TOOL, "warn-op-0021", PAYLOAD, prepare)  # a found, b rejected
    assert not failed.ok and failed.warnings == (W_ASSIGNED,)
    await stop(runner, db)

    runner2, db2 = await start(tmp_path, api)
    done = await runner2.mutate(TOOL, "warn-op-0021", PAYLOAD, prepare)
    assert done.ok and done.entity_id == 6
    assert done.verification is Verification.PENDING and done.warnings == (W_ASSIGNED,)
    await stop(runner2, db2)
