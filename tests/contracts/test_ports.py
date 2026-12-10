"""Shape of the data carried between modules."""

from __future__ import annotations

import dataclasses

import pytest

from miautrix_itflow_mcp.models import Scope
from miautrix_itflow_mcp.ports import (
    ReadKind,
    ReadOutcome,
    ScopedItem,
    VerifiedEntity,
    WriteResult,
)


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
