"""``ok=True`` after an error is only allowed when every step is known to be written.

Matrix: plans of two and three steps, a fault at step i (verify raises, verified=False,
recording ``written`` fails, recording ``succeeded`` fails), and a fault at the next step
(lost response, rejection, plain exception, nothing). A retry must finish the operation
without sending any accepted or uncertain step again.
"""

from __future__ import annotations

import asyncio

import pytest

from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.errors import ErrorCode, UpstreamRejected, UpstreamUncertain
from miautrix_itflow_mcp.models import Identity, Role, Scope, ToolName, Verification
from miautrix_itflow_mcp.ports import Plan, Step, VerifiedEntity, WriteResult
from miautrix_itflow_mcp.runner import WARNING_UNREAD, OperationRunner
from miautrix_itflow_mcp.storage import Database

TOOL = ToolName.COMPLETE_TASK
PAYLOAD = {"x": 1}
WARN = "name: ITFlow stored a different value."
VERIFY_FAULTS = ("verify_raises", "unverified")
RECORD_FAULTS = ("rec_written", "rec_succeeded")
FAULTS = (*VERIFY_FAULTS, *RECORD_FAULTS)
NEXT_MODES = ("lost", "rejected", "plain", "nothing")


class IDs:
    def current(self):
        return Identity("matrix-identity", Role.ORCHESTRATOR, frozenset({0}))


class Policy:
    def authorize_tool(self, identity, tool):
        return None

    def authorize_scope(self, identity, tool, scope):
        return None

    def allows(self, identity, scope):
        return True


class World:
    """The fake ITFlow plus the faults still to fire (each fires once)."""

    def __init__(self):
        self.posts: dict[str, int] = {}
        self.applied: set[str] = set()
        self.modes: dict[str, str] = {}
        self.verify_faults: dict[str, str] = {}
        self.consumed: list[str] = []

    async def write(self, endpoint, body):
        name = body["step"]
        self.posts[name] = self.posts.get(name, 0) + 1
        mode = self.modes.pop(name, None)
        if mode == "rejected":
            self.consumed.append(name)
            raise UpstreamRejected(ErrorCode.RATE_LIMITED, "slow", True)
        self.applied.add(name)
        if mode == "lost":
            self.consumed.append(name)
            raise UpstreamUncertain("response lost")
        if mode == "plain":
            self.consumed.append(name)
            raise RuntimeError("boom")
        return WriteResult(body.get("id"), 1)


class FaultDB(Database):
    fail_once: tuple[str, str] | None = None

    async def set_step(self, identity, op_id, name, status, *args, **kwargs):
        if self.fail_once == (name, status):
            self.fail_once = None
            raise OSError("disk")
        await super().set_step(identity, op_id, name, status, *args, **kwargs)


def build_plan(world, count, *, no_id_last=False, many_warnings=None):
    steps = []
    for index in range(count):
        name = f"s{index}"
        entity_id = 10 + index

        async def verify(written, name=name, entity_id=entity_id):
            fault = world.verify_faults.pop(name, None)
            if fault == "verify_raises":
                from miautrix_itflow_mcp.errors import AppError

                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "Read failed.", True)
            if fault == "unverified":
                return VerifiedEntity(entity_id, {"id": entity_id}, False, (WARN,))
            if fault == "cancel":
                raise asyncio.CancelledError
            if many_warnings and name == "s0":
                return VerifiedEntity(entity_id, {"id": entity_id}, False, many_warnings)
            return VerifiedEntity(entity_id, {"id": entity_id})

        async def reconcile(name=name, entity_id=entity_id):
            if name in world.applied:
                return VerifiedEntity(entity_id, {"id": entity_id})
            return None

        steps.append(
            Step(
                name,
                next(iter(WriteEndpoint)),
                {"step": name}
                if no_id_last and index == count - 1
                else {"step": name, "id": entity_id},
                verify,
                reconcile,
            )
        )
    return Plan("task", Scope(0), steps)


async def setup(tmp_path, count, fault, index, mode):
    world = World()
    db = FaultDB(tmp_path / "matrix.sqlite")
    await db.start()
    runner = OperationRunner(IDs(), Policy(), world, db)
    name = f"s{index}"
    if fault in VERIFY_FAULTS:
        world.verify_faults[name] = fault
    elif fault == "rec_written":
        db.fail_once = (name, "written")
    else:
        db.fail_once = (name, "succeeded")
    if mode != "nothing" and index + 1 < count:
        world.modes[f"s{index + 1}"] = mode
    plan = build_plan(world, count)

    async def prepare(identity, ref):
        return plan

    return world, db, runner, prepare


async def step_states(db, count):
    return [
        await db.step_status("matrix-identity", "matrix-op-0001", f"s{i}") for i in range(count)
    ]


def dump(result):
    return result.model_dump(mode="json")


@pytest.mark.anyio
@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("mode", NEXT_MODES)
async def test_ok_only_when_every_step_is_known_written(tmp_path, count, fault, mode):
    for index in range(count - 1):
        sub = tmp_path / f"i{index}"
        sub.mkdir()
        await _run_case(sub, count, fault, index, mode)


async def _run_case(tmp_path, count, fault, index, mode):
    world, db, runner, prepare = await setup(tmp_path, count, fault, index, mode)
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)

    if first.ok:
        # Only legitimate when nothing at all went wrong after the fault.
        assert fault in VERIFY_FAULTS and mode == "nothing"
        assert await step_states(db, count) == ["succeeded"] * count
        assert first.verification is Verification.PENDING
    else:
        assert first.error.code in {ErrorCode.OUTCOME_UNKNOWN, ErrorCode.RATE_LIMITED}
        if fault in RECORD_FAULTS:
            assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
            assert first.warnings == ()
            assert world.posts == {f"s{k}": 1 for k in range(index + 1)}
        else:
            expected = WARN if fault == "unverified" else WARNING_UNREAD
            assert first.warnings == (expected,)

    world.modes.clear()
    second = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    if first.ok:
        assert dump(second) == dump(first)
    else:
        assert second.ok, second.error
        pending = fault in VERIFY_FAULTS
        assert second.verification is (Verification.PENDING if pending else Verification.VERIFIED)
        assert second.entity_id == 10 + count - 1
        assert second.warnings == (
            () if not pending else ((WARN,) if fault == "unverified" else (WARNING_UNREAD,))
        )
    assert await step_states(db, count) == ["succeeded"] * count
    assert (await db.lookup("matrix-identity", "matrix-op-0001"))["status"] == "succeeded"
    for k in range(count):
        # Every step is sent once; only a rejected one (nothing written) is sent again.
        allowed = 2 if f"s{k}" in world.consumed and mode == "rejected" else 1
        assert world.posts[f"s{k}"] == allowed, (k, world.posts)
    before = dict(world.posts)
    third = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert dump(third) == dump(second) and world.posts == before
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.parametrize("fault", FAULTS)
async def test_fault_at_the_last_step_may_still_return_ok_pending(tmp_path, count, fault):
    index = count - 1
    world, db, runner, prepare = await setup(tmp_path, count, fault, index, "nothing")
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert first.ok and first.verification is Verification.PENDING
    assert first.entity_id == 10 + index
    second = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert second.ok and second.entity_id == first.entity_id
    assert await step_states(db, count) == ["succeeded"] * count
    assert world.posts == {f"s{k}": 1 for k in range(count)}
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("fault", RECORD_FAULTS)
async def test_failure_result_names_no_entity_as_success(tmp_path, fault):
    world, db, runner, prepare = await setup(tmp_path, 2, fault, 0, "nothing")
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert not first.ok and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert first.entity_id is None and first.data is None
    assert world.posts == {"s0": 1}
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("count", [1, 2, 3])
async def test_reconciled_step_with_recording_failure_is_ok_only_if_it_is_the_last(tmp_path, count):
    for index in range(count):
        sub = tmp_path / f"r{index}"
        sub.mkdir()
        world = World()
        db = FaultDB(sub / "matrix.sqlite")
        await db.start()
        runner = OperationRunner(IDs(), Policy(), world, db)
        plan = build_plan(world, count)

        async def prepare(identity, ref, plan=plan):
            return plan

        world.modes[f"s{index}"] = "lost"
        first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
        assert not first.ok and first.error.code is ErrorCode.OUTCOME_UNKNOWN

        db.fail_once = (f"s{index}", "succeeded")
        second = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
        if index == count - 1:
            assert second.ok and second.verification is Verification.PENDING
            assert second.entity_id == 10 + index
        else:
            assert not second.ok and second.error.code is ErrorCode.OUTCOME_UNKNOWN
            assert world.posts == {f"s{k}": 1 for k in range(index + 1)}

        third = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
        assert third.ok and third.entity_id == 10 + count - 1
        assert world.posts == {f"s{k}": 1 for k in range(count)}
        assert await step_states(db, count) == ["succeeded"] * count
        await runner.shutdown()
        await db.close()


async def _plain_setup(tmp_path, count, *, no_id_last=False, many_warnings=None):
    world = World()
    db = FaultDB(tmp_path / "matrix.sqlite")
    await db.start()
    runner = OperationRunner(IDs(), Policy(), world, db)
    plan = build_plan(world, count, no_id_last=no_id_last, many_warnings=many_warnings)

    async def prepare(identity, ref):
        return plan

    return world, db, runner, prepare


@pytest.mark.anyio
@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("fault", ["rec_written", "verify_raises", "cancel"])
async def test_last_step_without_id_never_returns_an_earlier_entity(tmp_path, count, fault):
    world, db, runner, prepare = await _plain_setup(tmp_path, count, no_id_last=True)
    last = f"s{count - 1}"
    if fault == "rec_written":
        db.fail_once = (last, "written")
    elif fault == "rec_succeeded":
        db.fail_once = (last, "succeeded")
    else:
        world.verify_faults[last] = fault
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert not first.ok and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert first.entity_id is None and first.data is None
    message = first.error.message
    if "Known entity ID" in message:
        assert f"step 's{count - 2}'" in message
    second = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert second.ok and second.entity_id == 10 + count - 1
    assert world.posts == {f"s{k}": 1 for k in range(count)}
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_unknown_message_names_the_step_of_the_known_entity(tmp_path):
    world, db, runner, prepare = await _plain_setup(tmp_path, 2)
    world.modes["s1"] = "lost"
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert not first.ok and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert "Known entity ID: 10 (step 's0')." in first.error.message
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_fixed_warnings_survive_the_limit_of_ten(tmp_path):
    from miautrix_itflow_mcp.runner import WARNING_UNRECORDED

    many = tuple(f"other warning {i}" for i in range(12))
    world, db, runner, prepare = await _plain_setup(tmp_path, 2, many_warnings=many)
    world.verify_faults["s1"] = "verify_raises"
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert first.ok and len(first.warnings) == 10
    assert first.warnings[-1] == WARNING_UNREAD and first.warnings[:9] == many[:9]
    assert dump(await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)) == dump(first)
    await runner.shutdown()
    await db.close()

    sub = tmp_path / "unrecorded"
    sub.mkdir()
    world, db, runner, prepare = await _plain_setup(sub, 2, many_warnings=many)
    db.fail_once = ("s1", "succeeded")
    result = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert result.ok and len(result.warnings) == 10
    assert result.warnings[-1] == WARNING_UNRECORDED and result.warnings[:9] == many[:9]
    await runner.shutdown()
    await db.close()


def test_clean_reserves_room_for_both_fixed_warnings_and_keeps_order():
    from miautrix_itflow_mcp.runner import WARNING_UNRECORDED, _clean

    others = tuple(f"w{i}" for i in range(30))
    result = _clean((*others[:5], WARNING_UNREAD, *others[5:], WARNING_UNRECORDED))
    assert len(result) == 10
    assert result == (*others[:5], WARNING_UNREAD, *others[5:8], WARNING_UNRECORDED)
    assert max(len(WARNING_UNREAD), len(WARNING_UNRECORDED)) <= 200
    assert _clean((WARNING_UNREAD, WARNING_UNREAD)) == (WARNING_UNREAD,)


@pytest.mark.anyio
@pytest.mark.parametrize("count", [2, 3])
async def test_last_step_without_id_recorded_late_returns_only_its_own_entity(tmp_path, count):
    _world, db, runner, prepare = await _plain_setup(tmp_path, count, no_id_last=True)
    db.fail_once = (f"s{count - 1}", "succeeded")
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    # verify re-read the last step itself, so its own entity may be returned.
    assert first.ok and first.entity_id == 10 + count - 1
    assert first.verification is Verification.PENDING
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
@pytest.mark.parametrize("fault", RECORD_FAULTS)
async def test_recording_failure_message_names_the_step_of_the_entity(tmp_path, fault):
    _world, db, runner, prepare = await _plain_setup(tmp_path, 2)
    db.fail_once = ("s0", "written" if fault == "rec_written" else "succeeded")
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert not first.ok
    assert "Known entity ID: 10 (step 's0')." in first.error.message
    await runner.shutdown()
    await db.close()


@pytest.mark.anyio
async def test_cancel_at_last_step_keeps_earlier_warnings_in_the_failure(tmp_path):
    world, db, runner, prepare = await _plain_setup(tmp_path, 2, no_id_last=True)
    world.verify_faults["s0"] = "unverified"
    world.verify_faults["s1"] = "cancel"
    first = await runner.mutate(TOOL, "matrix-op-0001", PAYLOAD, prepare)
    assert not first.ok and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    assert first.warnings == (WARN,)
    await runner.shutdown()
    await db.close()
