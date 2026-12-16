"""Local metadata access requests for credentials (no secret or upstream access)."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ..errors import AppError, ErrorCode
from ..models import Identity, ToolName, ToolResult
from ..ports import AppContext, ReadOutcome
from . import register_tool


class _RequestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    credential_id: StrictInt = Field(gt=0)


async def _request(app: AppContext, args: _RequestArgs) -> ToolResult:
    async def call(identity: Identity) -> ReadOutcome:
        if app.database is None:
            raise AppError(ErrorCode.UNSUPPORTED, "Credential metadata requests are unavailable.")
        result = await app.database.request_credential_metadata(
            identity.name, identity.agent_id or identity.name, args.credential_id
        )
        return ReadOutcome.unscoped(
            "credential_metadata_request",
            {
                "request_id": result["request_id"],
                "credential_id": result["credential_id"],
                "status": result["status"],
            },
        )

    return await app.runner.read(ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS, call)


def register(mcp: MCPServer, app: AppContext) -> None:
    async def handler(args: _RequestArgs) -> ToolResult:
        return await _request(app, args)

    register_tool(
        mcp,
        app,
        ToolName.REQUEST_CREDENTIAL_METADATA_ACCESS,
        _RequestArgs,
        handler,
        description=(
            "Request local administrator review for metadata access to a credential ID. "
            "This records only the ID; it does not check ownership, access ITFlow, "
            "or expose secrets. "
            "Approval remains unavailable until trusted credential metadata can verify its client."
        ),
        destructive=False,
    )
