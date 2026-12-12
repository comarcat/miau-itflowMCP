"""Shape of the data carried between modules."""

from __future__ import annotations

import dataclasses

import pytest

from miautrix_itflow_mcp.compatibility import C15Runner
from miautrix_itflow_mcp.endpoints import WriteEndpoint
from miautrix_itflow_mcp.models import Scope
from miautrix_itflow_mcp.ports import (
    Plan,
    ReadKind,
    ReadOutcome,
    Runner,
    ScopedItem,
    Step,
    VerifiedEntity,
    WriteResult,
)
from miautrix_itflow_mcp.runner import OperationRunner


def test_write_result_extra_is_not_in_repr() -> None:
    result = WriteResult(insert_id=5, count=1, extra={"message": "UPSTREAM-BODY"})
    assert "UPSTREAM-BODY" not in repr(result)


def test_payloads_are_immutable() -> None:
    entity = VerifiedEntity(entity_id=1, data={})
    with pytest.raises(dataclasses.FrozenInstanceError):
        entity.entity_id = 2  # type: ignore[misc]
    assert ReadOutcome.unscoped("x", {}).scope is None


def _scope() -> Scope:
    return Scope(client_id=0)


def test_single_outcome() -> None:
    outcome = ReadOutcome.single("ticket", 7, {"a": 1}, _scope())
    assert outcome.kind is ReadKind.SINGLE
    assert outcome.scope == _scope()
    assert outcome.entity_id == 7


def test_listing_outcome_with_and_without_parent() -> None:
    item = ScopedItem(_scope(), {"a": 1})
    outcome = ReadOutcome.listing("ticket_list", [item], parent=Scope(0, 3))
    assert outcome.kind is ReadKind.LISTING
    assert outcome.items == (item,)
    assert outcome.parent == Scope(0, 3)
    assert ReadOutcome.listing("ticket_list", []).items == ()


def test_unscoped_outcome() -> None:
    outcome = ReadOutcome.unscoped("health", {"ok": True})
    assert outcome.kind is ReadKind.UNSCOPED
    assert outcome.scope is None
    assert outcome.items == ()


def test_scope_cannot_be_omitted() -> None:
    with pytest.raises(TypeError):
        ReadOutcome("x")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ReadOutcome.single("x", 1, {})  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="single"):
        ReadOutcome(ReadKind.SINGLE, "x", entity_id=1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kind": ReadKind.SINGLE, "entity_id": 1, "scope": Scope(0), "parent": Scope(0)},
        {
            "kind": ReadKind.SINGLE,
            "entity_id": 1,
            "scope": Scope(0),
            "items": (ScopedItem(Scope(0), {}),),
        },
        {"kind": ReadKind.SINGLE, "scope": Scope(0)},
        {"kind": ReadKind.LISTING, "scope": Scope(0)},
        {"kind": ReadKind.LISTING, "data": {"leak": 1}},
        {"kind": ReadKind.LISTING, "entity_id": 3},
        {"kind": ReadKind.UNSCOPED, "scope": Scope(0)},
        {"kind": ReadKind.UNSCOPED, "items": (ScopedItem(Scope(0), {}),)},
        {"kind": ReadKind.UNSCOPED, "parent": Scope(0)},
        {"kind": ReadKind.UNSCOPED, "entity_id": 1},
    ],
)
def test_inconsistent_outcomes_raise(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"single|listing|unscoped"):
        ReadOutcome(entity_type="x", **kwargs)  # type: ignore[arg-type]


def test_entity_type_is_required() -> None:
    with pytest.raises(ValueError, match="entity_type"):
        ReadOutcome.unscoped("", {})


async def _verify(result: WriteResult) -> VerifiedEntity:
    return VerifiedEntity(entity_id=1, data={})


async def _reconcile() -> VerifiedEntity | None:
    return None


def _step(name: str) -> Step:
    endpoint = next(iter(WriteEndpoint))
    return Step(name, endpoint, {}, _verify, _reconcile)


def test_plan_with_steps() -> None:
    plan = Plan("x", _scope(), [_step("a"), _step("b")])
    assert plan.already_satisfied is None
    assert plan.precheck is None


def test_plan_already_satisfied_has_no_steps() -> None:
    plan = Plan("x", _scope(), [], already_satisfied=VerifiedEntity(1, {}))
    assert not plan.steps


def test_plan_keeps_precheck() -> None:
    async def precheck() -> None:
        return None

    assert Plan("x", _scope(), [_step("a")], precheck=precheck).precheck is precheck


def test_plan_without_steps_needs_already_satisfied() -> None:
    with pytest.raises(ValueError, match="already_satisfied"):
        Plan("x", _scope(), [])


def test_plan_with_steps_cannot_be_already_satisfied() -> None:
    with pytest.raises(ValueError, match="already_satisfied"):
        Plan("x", _scope(), [_step("a")], already_satisfied=VerifiedEntity(1, {}))


def test_plan_step_names_are_unique() -> None:
    with pytest.raises(ValueError, match="unique"):
        Plan("x", _scope(), [_step("a"), _step("a")])


def test_verified_entity_and_read_outcome_warning_defaults() -> None:
    from miautrix_itflow_mcp.models import Scope
    from miautrix_itflow_mcp.ports import ReadOutcome, VerifiedEntity

    entity = VerifiedEntity(1, {})
    assert entity.verified is True and entity.warnings == ()
    assert VerifiedEntity(1, {}, False, ("w",)).warnings == ("w",)
    assert ReadOutcome.single("t", 1, {}, Scope(0)).warnings == ()
    assert ReadOutcome.single("t", 1, {}, Scope(0), warnings=("n",)).warnings == ("n",)
    assert ReadOutcome.listing("t", [], warnings=("n",)).warnings == ("n",)
    assert ReadOutcome.unscoped("t", {}, warnings=("n",)).warnings == ("n",)


def test_every_runner_implementation_provides_the_whole_protocol() -> None:
    """ERR-051: a wrapper that forgets a method sends refusals to nowhere.

    ``C15Runner`` wraps the real runner in every deployment, and it shipped
    without ``audit_refusal``. The tool wrapper reached it through
    ``cast(Any, ...)``, so mypy could not see the hole and every refusal became
    an opaque error with no audit row. The cast is gone; this keeps the next
    wrapper honest, including one added without touching the protocol.
    """
    required = {
        name
        for name in dir(Runner)
        if not name.startswith("_") and callable(getattr(Runner, name, None))
    }
    assert {"read", "mutate", "audit_refusal"} <= required
    for implementation in (OperationRunner, C15Runner):
        missing = sorted(name for name in required if not hasattr(implementation, name))
        assert not missing, f"{implementation.__name__} is missing {missing}"
