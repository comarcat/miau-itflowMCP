"""1.11: how several agents divide a project without doing the same work twice.

The owner already runs several agents at once, and until now nothing stopped two of them
picking up the same ticket. A claim is the smallest thing that fixes that, and it is
deliberately **local**: ITFlow has no field for it, so a claim is true inside this server
and nowhere else. These tests assert that boundary as firmly as they assert the feature,
because a claim that quietly wrote something into ITFlow would be worse than no claim.

A note on how a second agent appears here. The stdio identity is fixed for the life of a
process, so two agents means two processes. ``kit.override(role=...)`` closes and rebuilds
the stack over the *same* SQLite file, which is exactly the real situation: the identities
``executor``, ``orchestrator`` and ``owner`` are different agents sharing one store.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import LOCAL_WRITES, MUTATIONS, READ_TOOLS, Role, ToolName

pytestmark = pytest.mark.anyio

# One client and one project the identity may act in. Every ToolKit identity shares these,
# which is what makes the override trick above a change of agent and nothing else.
_SCOPES = {"client_ids": [17], "project_ids": [1], "ticket_ids": []}


def _visible(kit: ToolKit, **values: object) -> int:
    row = kit.fake.seed_ticket(
        ticket_client_id=17, ticket_project_id=1, ticket_subject="Work to divide", **values
    )
    return int(row["ticket_id"])


def _hidden(kit: ToolKit) -> int:
    """A ticket of another client: in the server's allowlist, outside this identity's."""
    row = kit.fake.seed_ticket(
        ticket_client_id=18, ticket_project_id=1, ticket_subject="Somebody else's work"
    )
    return int(row["ticket_id"])


# ------------------------------------------------------------------ what a claim is


def test_claims_are_local_writes_and_never_reach_itflow() -> None:
    from miautrix_itflow_mcp.endpoints import WriteEndpoint

    assert {
        ToolName.CLAIM_WORK_PACKAGE,
        ToolName.RELEASE_WORK_PACKAGE,
        ToolName.HANDOVER_WORK_PACKAGE,
    } == LOCAL_WRITES - {ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS}
    assert MUTATIONS.isdisjoint(LOCAL_WRITES)
    # Listing claims changes nothing, so it is an ordinary read.
    assert ToolName.LIST_WORK_CLAIMS in READ_TOOLS
    # And no endpoint exists that any of them could be posting to.
    assert not any("claim" in endpoint.value for endpoint in WriteEndpoint)


async def test_claiming_posts_nothing_to_itflow(tmp_path: Path) -> None:
    """The assertion that matters most in this file."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        before = [entry for entry in kit.fake.requests if entry["method"] == "POST"]

        result = await kit.call("claim_work_package", ticket_id=ticket_id, intent="Investigating")
        assert result.ok, result.error

        after = [entry for entry in kit.fake.requests if entry["method"] == "POST"]
        assert after == before, "claiming a work package wrote to ITFlow"


async def test_a_claim_names_its_holder_and_its_deadline(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)

        result = await kit.call(
            "claim_work_package", ticket_id=ticket_id, minutes=30, intent="Reading   the logs"
        )
        assert result.ok, result.error
        assert result.data["ticket_id"] == ticket_id
        assert result.data["identity"] == "executor"
        # Whitespace is collapsed, so the same intent typed twice is the same string.
        assert result.data["intent"] == "Reading the logs"
        assert result.data["handed_over_from"] is None
        deadline = datetime.fromisoformat(result.data["expires_at"])
        assert datetime.now(UTC) < deadline < datetime.now(UTC) + timedelta(minutes=31)


async def test_the_tool_takes_no_operation_id(tmp_path: Path) -> None:
    """There is no POST to replay, so an idempotency key would be ceremony."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        published = await kit.published_tool("claim_work_package")
        assert "operation_id" not in published.input_schema["properties"]
        assert published.annotations.read_only_hint is False


# --------------------------------------------------------------------- conflict


async def test_a_second_identity_cannot_take_a_held_claim(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        first = await kit.call("claim_work_package", ticket_id=ticket_id)
        assert first.ok, first.error

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            second = await other.call("claim_work_package", ticket_id=ticket_id)
            assert not second.ok
            assert second.error is not None
            assert second.error.code is ErrorCode.CONFLICT

            # The second agent can still see who holds it, which is the point of claiming.
            listing = await other.call("list_work_claims", ticket_id=ticket_id)
            assert listing.ok, listing.error
            assert listing.data["items"][0]["identity"] == "executor"


async def test_claiming_twice_extends_instead_of_failing(tmp_path: Path) -> None:
    """A retry after a network wobble must not look like somebody else holding it."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        first = await kit.call("claim_work_package", ticket_id=ticket_id, minutes=10)
        second = await kit.call("claim_work_package", ticket_id=ticket_id, minutes=60)

        assert second.ok, second.error
        assert second.data["claimed_at"] == first.data["claimed_at"], "the claim was restarted"
        assert second.data["expires_at"] > first.data["expires_at"]


async def test_an_expired_claim_holds_nothing(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id, minutes=1)
        # Age the claim rather than the clock: the store compares ISO-8601 strings, and a
        # past expiry is exactly what an abandoned agent leaves behind.
        await kit.app.database.admin_write(
            lambda db: db.execute(
                "UPDATE work_claims SET expires_at='2000-01-01T00:00:00+00:00' WHERE ticket_id=?",
                (ticket_id,),
            )
        )

        live = await kit.call("list_work_claims")
        assert live.data["items"] == []
        stale = await kit.call("list_work_claims", include_expired=True)
        assert [item["ticket_id"] for item in stale.data["items"]] == [ticket_id]

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            taken = await other.call("claim_work_package", ticket_id=ticket_id)
            assert taken.ok, taken.error
            assert taken.data["identity"] == "orchestrator"


# --------------------------------------------------------------------- release


async def test_only_the_holder_may_release(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id)

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            refused = await other.call("release_work_package", ticket_id=ticket_id)
            assert not refused.ok
            assert refused.error is not None
            assert refused.error.code is ErrorCode.FORBIDDEN

        released = await kit.call("release_work_package", ticket_id=ticket_id)
        assert released.ok, released.error
        assert released.data["released_from"] == "executor"
        assert (await kit.call("list_work_claims")).data["items"] == []


async def test_releasing_something_unclaimed_says_so(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        result = await kit.call("release_work_package", ticket_id=ticket_id)
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND


async def test_force_release_needs_the_owner_role(tmp_path: Path) -> None:
    """Clearing somebody else's claim is for an agent that will not come back."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id)

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            refused = await other.call("release_work_package", ticket_id=ticket_id, force=True)
            assert not refused.ok
            assert refused.error is not None
            assert refused.error.code is ErrorCode.FORBIDDEN

        async with kit.override(role=Role.OWNER) as boss:
            forced = await boss.call("release_work_package", ticket_id=ticket_id, force=True)
            assert forced.ok, forced.error
            assert forced.data["released_from"] == "executor"


async def test_a_refused_force_release_leaves_the_claim_alone(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        claimed = await kit.call("claim_work_package", ticket_id=ticket_id)

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            await other.call("release_work_package", ticket_id=ticket_id, force=True)

        still = await kit.call("list_work_claims", ticket_id=ticket_id)
        assert still.data["items"][0]["expires_at"] == claimed.data["expires_at"]


# -------------------------------------------------------------------- handover


async def test_a_handover_moves_the_claim_and_records_where_it_came_from(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        claimed = await kit.call("claim_work_package", ticket_id=ticket_id, intent="Half done")
        assert claimed.ok, claimed.error

        moved = await kit.call(
            "handover_work_package", ticket_id=ticket_id, to_identity="orchestrator"
        )
        assert moved.ok, moved.error
        assert moved.data["identity"] == "orchestrator"
        assert moved.data["handed_over_from"] == "executor"
        # The intent carries over when the caller does not replace it: the receiving agent
        # needs to know what the work was, and silence would throw that away.
        assert moved.data["intent"] == "Half done"

        # The one who handed over no longer holds it.
        orphaned = await kit.call("release_work_package", ticket_id=ticket_id)
        assert not orphaned.ok
        assert orphaned.error is not None
        assert orphaned.error.code is ErrorCode.FORBIDDEN

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            released = await other.call("release_work_package", ticket_id=ticket_id)
            assert released.ok, released.error


async def test_a_handover_to_an_unknown_identity_is_refused(tmp_path: Path) -> None:
    """Otherwise a handover is a quiet way to park work with nobody."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id)

        result = await kit.call(
            "handover_work_package", ticket_id=ticket_id, to_identity="nobody-here"
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND
        # And the claim is where it was.
        held = await kit.call("list_work_claims", ticket_id=ticket_id)
        assert held.data["items"][0]["identity"] == "executor"


async def test_handing_over_to_yourself_is_invalid(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id)

        result = await kit.call(
            "handover_work_package", ticket_id=ticket_id, to_identity="executor"
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.INVALID_INPUT


async def test_only_the_holder_may_hand_over(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        await kit.call("claim_work_package", ticket_id=ticket_id)

        async with kit.override(role=Role.ORCHESTRATOR) as other:
            result = await other.call(
                "handover_work_package", ticket_id=ticket_id, to_identity="owner"
            )
            assert not result.ok
            assert result.error is not None
            assert result.error.code is ErrorCode.FORBIDDEN


async def test_handing_over_something_unclaimed_says_so(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        result = await kit.call(
            "handover_work_package", ticket_id=ticket_id, to_identity="orchestrator"
        )
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND


# ----------------------------------------------------------------------- scope


async def test_a_ticket_outside_scope_answers_like_one_that_does_not_exist(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        hidden = _hidden(kit)

        refused = await kit.call("claim_work_package", ticket_id=hidden)
        missing = await kit.call("claim_work_package", ticket_id=999_999)
        assert not refused.ok and not missing.ok
        assert refused.error is not None and missing.error is not None
        assert refused.error.code is missing.error.code is ErrorCode.NOT_FOUND
        assert refused.error.message == missing.error.message


async def test_a_refused_claim_is_not_stored(tmp_path: Path) -> None:
    """The scope check runs before the write, so nothing is stored and then hidden."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        hidden = _hidden(kit)
        await kit.call("claim_work_package", ticket_id=hidden)

        stored = await kit.app.database.work_claims(include_expired=True)
        assert stored == [], "a claim was stored for a ticket outside the caller's scope"


async def test_a_listing_hides_claims_outside_scope(tmp_path: Path) -> None:
    """A claim another agent holds in another client must not leak through the listing."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES) as kit:
        mine = _visible(kit)
        theirs = _hidden(kit)
        await kit.call("claim_work_package", ticket_id=mine)
        # Written under the store's own API, as an agent in another client would have.
        await kit.app.database.claim_work(
            ticket_id=theirs,
            identity="somebody-else",
            agent_id="",
            client_id=18,
            project_id=1,
            minutes=60,
            intent="Not your business",
        )

        listing = await kit.call("list_work_claims")
        assert listing.ok, listing.error
        assert [item["ticket_id"] for item in listing.data["items"]] == [mine]
        assert "Not your business" not in listing.model_dump_json()


# ------------------------------------------------------------------- read only


async def test_read_only_mode_blocks_every_claim_tool(tmp_path: Path) -> None:
    """An operator who asks for a read-only server is asking for an inert one."""
    async with ToolKit(tmp_path, role=Role.EXECUTOR, scopes=_SCOPES, read_only=True) as kit:
        ticket_id = _visible(kit)
        for tool, arguments in (
            ("claim_work_package", {}),
            ("release_work_package", {}),
            ("handover_work_package", {"to_identity": "orchestrator"}),
        ):
            result = await kit.call(tool, ticket_id=ticket_id, **arguments)
            assert not result.ok, tool
            assert result.error is not None
            assert result.error.code is ErrorCode.FORBIDDEN, tool

        # Listing is a read and stays available.
        listing = await kit.call("list_work_claims")
        assert listing.ok, listing.error


async def test_a_reader_cannot_claim_but_can_list(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes=_SCOPES) as kit:
        ticket_id = _visible(kit)
        refused = await kit.call("claim_work_package", ticket_id=ticket_id)
        assert not refused.ok
        assert refused.error is not None
        assert refused.error.code is ErrorCode.FORBIDDEN

        listing = await kit.call("list_work_claims")
        assert listing.ok, listing.error
