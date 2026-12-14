"""Work claims: how several agents divide a project without colliding (1.11).

These four tools are the only ones that change state **in this server** and nothing at
all in ITFlow. That distinction is deliberate and has two consequences worth stating
before the code:

* There is no ``operation_id``. A mutation needs one because a POST that may or may not
  have landed must be reconciled rather than repeated. A claim is one serialized SQLite
  transaction: a second identical call is the same answer, so there is nothing to
  reconcile and an idempotency key would be ceremony.
* ``MCP_READ_ONLY`` still blocks them. An operator who asks for a read-only server is
  asking for an inert one, and a claim is state.

**A claim is true only inside this server.** ITFlow has no field for it -- the one that
looks close, ``ticket_assigned_to``, means something else and people use it -- so a human
working in ITFlow's own interface will not see that an agent holds a ticket. Inventing a
second meaning for an ITFlow column to make it visible would be worse: it would put a
machine's bookkeeping in a field a person reads.

The scope check happens **inside** the call, before the write, and not only afterwards in
the runner. For a read it does not matter whether the filter runs after the fetch, because
nothing changed; for a claim it does, because a claim stored and then hidden is still
stored. The runner checks the same scope again on the way out, which is a backstop rather
than a duplicate.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from ..endpoints import ReadEndpoint
from ..entities import Ticket
from ..errors import AppError, ErrorCode
from ..models import Identity, Role, Scope, ToolName, ToolResult
from ..ports import AppContext, ReadOutcome, ScopedItem, current_settings
from . import register_tool

_DEFAULT_MINUTES = 60
_MAX_MINUTES = 24 * 60
_MAX_INTENT = 500
_MAX_CLAIMS = 500

_CLAIMED_BY_ANOTHER = "Another identity holds this work package."
_NOT_THE_HOLDER = "This work package is held by another identity."
_NOT_CLAIMED = "This work package is not claimed."
_NO_STORE = "Work claims are not available on this server."


def _store(app: AppContext) -> Any:
    database = app.database
    if database is None:
        # A context without the operations store cannot keep a claim, and pretending to
        # would be the worst outcome: an agent told it holds something it does not.
        raise AppError(ErrorCode.UNSUPPORTED, _NO_STORE)
    return database


def _clean_intent(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ValueError("invalid intent")
    return cleaned


class _ClaimArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: StrictInt = Field(gt=0, description="The work package to claim.")
    minutes: StrictInt = Field(
        default=_DEFAULT_MINUTES,
        ge=1,
        le=_MAX_MINUTES,
        description=(
            "How long the claim lasts before it frees itself, 1 to 1440 minutes. Claim "
            "again to extend it."
        ),
    )
    intent: StrictStr | None = Field(
        default=None,
        min_length=1,
        max_length=_MAX_INTENT,
        description="What you intend to do, for another agent or an operator to read.",
    )

    @field_validator("intent")
    @classmethod
    def _intent_clean(cls, value: str | None) -> str | None:
        return _clean_intent(value)


class _ReleaseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: StrictInt = Field(gt=0, description="The work package to release.")
    force: StrictBool = Field(
        default=False,
        description=(
            "Release a claim held by another identity. Owner role only; for clearing a "
            "claim left behind by an agent that will not come back."
        ),
    )


class _HandoverArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: StrictInt = Field(gt=0, description="The work package to hand over.")
    to_identity: StrictStr = Field(
        min_length=1,
        max_length=100,
        description="The identity that takes over. It must already exist on this server.",
    )
    minutes: StrictInt = Field(
        default=_DEFAULT_MINUTES,
        ge=1,
        le=_MAX_MINUTES,
        description="How long the new claim lasts. The term starts now, not when you claimed it.",
    )
    intent: StrictStr | None = Field(
        default=None,
        min_length=1,
        max_length=_MAX_INTENT,
        description="What is left to do. Omit it to keep the intent already recorded.",
    )

    @field_validator("intent")
    @classmethod
    def _intent_clean(cls, value: str | None) -> str | None:
        return _clean_intent(value)


class _ListClaimsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: StrictInt | None = Field(
        default=None, gt=0, description="Only the claim on this work package."
    )
    include_expired: StrictBool = Field(
        default=False,
        description=(
            "Include claims whose term has run out. An expired claim holds nothing; it is "
            "shown only so an operator can see what an agent abandoned."
        ),
    )


def _claim_payload(row: dict[str, Any]) -> dict[str, Any]:
    """What a claim looks like to a caller.

    The holder's identity name is in it on purpose: handing work over requires naming the
    other agent, and an identity name is this server's own bookkeeping, never a client's
    data. The agent id goes with it because a name can be changed and that cannot.
    """
    return {
        "ticket_id": int(row["ticket_id"]),
        "identity": row["identity"],
        "agent_id": row["agent_id"] or None,
        "claimed_at": row["claimed_at"],
        "expires_at": row["expires_at"],
        "intent": row["intent"] or None,
        "handed_over_from": row["handed_over_from"],
    }


def _claim_scope(row: dict[str, Any]) -> Scope:
    project = row["project_id"]
    return Scope(
        client_id=int(row["client_id"]),
        project_id=None if project is None else int(project),
        ticket_id=int(row["ticket_id"]),
    )


async def _ticket_scope(app: AppContext, ticket_id: int) -> tuple[Scope, Ticket]:
    """Read the ticket from ITFlow so the claim is scoped by ITFlow's own answer.

    A claim must not be able to invent a scope. Reading the ticket first also means a
    ticket that does not exist and one outside the caller's scope fail identically, which
    is the behaviour every other tool here has.
    """
    rows = await app.api.read(ReadEndpoint.TICKETS, {"ticket_id": ticket_id})
    if not rows:
        raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
    ticket = Ticket.from_api(rows[0])
    return ticket.scope(), ticket


async def _claim(app: AppContext, args: _ClaimArgs) -> ToolResult:
    async def call(identity: Identity) -> ReadOutcome:
        database = _store(app)
        scope, _ticket = await _ticket_scope(app, args.ticket_id)
        # Before the write, not after: see the module docstring.
        app.policy.authorize_scope(identity, ToolName.CLAIM_WORK_PACKAGE, scope)
        ours, row = await database.claim_work(
            ticket_id=args.ticket_id,
            identity=identity.name,
            agent_id=identity.agent_id or "",
            client_id=scope.client_id,
            project_id=scope.project_id,
            minutes=args.minutes,
            intent=args.intent or "",
        )
        if not ours:
            raise AppError(ErrorCode.CONFLICT, _CLAIMED_BY_ANOTHER)
        return ReadOutcome.single(
            "work_claim", args.ticket_id, _claim_payload(row), _claim_scope(row)
        )

    return await app.runner.read(ToolName.CLAIM_WORK_PACKAGE, call)


async def _release(app: AppContext, args: _ReleaseArgs) -> ToolResult:
    async def call(identity: Identity) -> ReadOutcome:
        database = _store(app)
        if args.force and identity.role is not Role.OWNER:
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")
        scope, _ticket = await _ticket_scope(app, args.ticket_id)
        app.policy.authorize_scope(identity, ToolName.RELEASE_WORK_PACKAGE, scope)
        released, row = await database.release_work(
            ticket_id=args.ticket_id, identity=identity.name, force=args.force
        )
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, _NOT_CLAIMED)
        if not released:
            raise AppError(ErrorCode.FORBIDDEN, _NOT_THE_HOLDER)
        return ReadOutcome.single(
            "work_claim_release",
            args.ticket_id,
            {"ticket_id": args.ticket_id, "released_from": row["identity"]},
            scope,
        )

    return await app.runner.read(ToolName.RELEASE_WORK_PACKAGE, call)


async def _handover(app: AppContext, args: _HandoverArgs) -> ToolResult:
    async def call(identity: Identity) -> ReadOutcome:
        database = _store(app)
        if args.to_identity == identity.name:
            raise AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments.")
        scope, _ticket = await _ticket_scope(app, args.ticket_id)
        app.policy.authorize_scope(identity, ToolName.HANDOVER_WORK_PACKAGE, scope)
        # The receiving identity must exist, or a handover is a quiet way to park work
        # with nobody. Its own scope is not checked here: this server cannot widen what
        # that identity may do, and its next call is authorised as any other.
        if not await _identity_exists(app, args.to_identity):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
        moved, row = await database.handover_work(
            ticket_id=args.ticket_id,
            identity=identity.name,
            to_identity=args.to_identity,
            minutes=args.minutes,
            intent=args.intent or "",
        )
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, _NOT_CLAIMED)
        if not moved:
            raise AppError(ErrorCode.FORBIDDEN, _NOT_THE_HOLDER)
        return ReadOutcome.single(
            "work_claim", args.ticket_id, _claim_payload(row), _claim_scope(row)
        )

    return await app.runner.read(ToolName.HANDOVER_WORK_PACKAGE, call)


async def _identity_exists(app: AppContext, name: str) -> bool:
    """Whether this server knows that identity.

    ``current_settings`` is the right source rather than ``app.settings`` directly: with
    runtime reload enabled an identity added since start-up must count, and one revoked
    since start-up must not.
    """
    return any(item.name == name for item in current_settings(app).identities)


async def _list_claims(app: AppContext, args: _ListClaimsArgs) -> ToolResult:
    async def call(_identity: Identity) -> ReadOutcome:
        database = _store(app)
        rows = await database.work_claims(
            ticket_ids=None if args.ticket_id is None else [args.ticket_id],
            include_expired=args.include_expired,
        )
        return ReadOutcome.listing(
            "work_claim_list",
            tuple(ScopedItem(_claim_scope(row), _claim_payload(row)) for row in rows[:_MAX_CLAIMS]),
        )

    return await app.runner.read(ToolName.LIST_WORK_CLAIMS, call)


def register(mcp: MCPServer, app: AppContext) -> None:
    """Register the four coordination tools. None of them touches ITFlow."""

    async def claim_handler(args: _ClaimArgs) -> ToolResult:
        return await _claim(app, args)

    async def release_handler(args: _ReleaseArgs) -> ToolResult:
        return await _release(app, args)

    async def handover_handler(args: _HandoverArgs) -> ToolResult:
        return await _handover(app, args)

    async def list_handler(args: _ListClaimsArgs) -> ToolResult:
        return await _list_claims(app, args)

    register_tool(
        mcp,
        app,
        ToolName.CLAIM_WORK_PACKAGE,
        _ClaimArgs,
        claim_handler,
        description=(
            "Claim a work package so other agents do not work on it at the same time. The "
            "claim expires on its own, and claiming again extends it. Nothing is written to "
            "ITFlow: a person looking at the ticket there will not see the claim."
        ),
        destructive=False,
    )
    register_tool(
        mcp,
        app,
        ToolName.RELEASE_WORK_PACKAGE,
        _ReleaseArgs,
        release_handler,
        description=(
            "Give up your claim on a work package. Only the holder may release it, unless "
            "you are the owner and pass force."
        ),
        destructive=False,
    )
    register_tool(
        mcp,
        app,
        ToolName.HANDOVER_WORK_PACKAGE,
        _HandoverArgs,
        handover_handler,
        description=(
            "Pass your claim to another identity, recording where it came from. The new "
            "claim's term starts now. Only the holder may hand over."
        ),
        destructive=False,
    )
    register_tool(
        mcp,
        app,
        ToolName.LIST_WORK_CLAIMS,
        _ListClaimsArgs,
        list_handler,
        description=(
            "List the work packages currently claimed in your authorized scope, who holds "
            "each one and until when. Read-only."
        ),
        destructive=False,
    )
