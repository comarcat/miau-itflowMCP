"""Shape of the data carried between modules."""

from __future__ import annotations

import dataclasses

import pytest

from miautrix_itflow_mcp.ports import ReadOutcome, VerifiedEntity, WriteResult


def test_write_result_extra_is_not_in_repr() -> None:
    result = WriteResult(insert_id=5, count=1, extra={"message": "UPSTREAM-BODY"})
    assert "UPSTREAM-BODY" not in repr(result)


def test_payloads_are_immutable() -> None:
    entity = VerifiedEntity(entity_id=1, data={})
    with pytest.raises(dataclasses.FrozenInstanceError):
        entity.entity_id = 2  # type: ignore[misc]
    assert ReadOutcome("x", None, {}).scope is None
