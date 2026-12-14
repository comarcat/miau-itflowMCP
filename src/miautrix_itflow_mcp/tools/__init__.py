"""Shared strict MCP tool registration helpers for all tool modules."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, ValidationError

from ..errors import AppError, ErrorCode
from ..models import LOCAL_WRITES, MUTATIONS, ToolName, ToolResult
from ..ports import AppContext

logger = logging.getLogger(__name__)


class _PermissiveArguments(ArgModelBase):
    """SDK call envelope: preserve arbitrary fields for our strict validator."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    def model_dump_one_level(self) -> dict[str, Any]:
        values = super().model_dump_one_level()
        values.update(self.__pydantic_extra__ or {})
        return values


def register_tool[ArgsT: BaseModel](
    mcp: MCPServer,
    app: AppContext,
    name: ToolName,
    args_model: type[ArgsT],
    handler: Callable[[ArgsT], Awaitable[ToolResult]],
    *,
    description: str,
    destructive: bool,
) -> None:
    """Register strict arguments and a structured ``ToolResult`` response.

    Each argument model must set ``ConfigDict(extra="forbid")``. The SDK validates
    against a permissive internal model so bad inputs reach this wrapper and become a
    normal ToolResult; its published JSON schema is replaced with the strict model schema.
    MCP calls with an operation_id are replay-safe through the operation runner, hence
    mutations advertise idempotence. Destructive is true for mutation tools that update
    or resolve existing records; creation and append-only tools remain false.
    """
    if not isinstance(name, ToolName):
        raise ValueError("unknown tool name")
    if mcp._tool_manager.get_tool(name.value) is not None:
        raise ValueError(f"tool {name.value!r} is already registered")
    if args_model.model_config.get("extra") != "forbid":
        raise TypeError("tool argument models must forbid extra fields")
    mutation = name in MUTATIONS
    # A local write changes this server's own state and nothing in ITFlow (1.11), so it
    # needs no operation_id -- there is no POST to replay -- but it must not advertise
    # itself as read-only either, because it does change something.
    local_write = name in LOCAL_WRITES
    if mutation and "operation_id" not in args_model.model_fields:
        raise TypeError("mutating tool argument models must require operation_id")
    if local_write and "operation_id" in args_model.model_fields:
        raise TypeError("a local write has no POST to replay and must not take operation_id")
    if not mutation and destructive:
        raise TypeError("read-only tools cannot be marked destructive")

    async def invoke(**arguments: Any) -> ToolResult:
        identity = None
        started = time.monotonic()
        try:
            identity = app.identities.current()
            app.policy.authorize_tool(identity, name)
        except AppError as exc:
            if await app.runner.audit_refusal(identity, name, exc, started):
                return ToolResult.failure(exc)
            return ToolResult.failure(
                AppError(
                    ErrorCode.INTERNAL,
                    "The request was refused, but its audit record could not be saved.",
                )
            )
        try:
            parsed = args_model.model_validate(arguments)
        except (ValidationError, TypeError, ValueError):
            error = AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments.")
            if await app.runner.audit_refusal(identity, name, error, started):
                return ToolResult.failure(error)
            return ToolResult.failure(
                AppError(
                    ErrorCode.INTERNAL,
                    "The request was refused, but its audit record could not be saved.",
                )
            )
        try:
            return await handler(parsed)
        except AppError as exc:
            if await app.runner.audit_refusal(identity, name, exc, started):
                return ToolResult.failure(exc)
            return ToolResult.failure(
                AppError(
                    ErrorCode.INTERNAL,
                    "The request was refused, but its audit record could not be saved.",
                )
            )
        except Exception as exc:
            logger.error("Tool %s failed unexpectedly (%s).", name.value, type(exc).__name__)
            error = AppError(ErrorCode.INTERNAL, "The request could not be completed.")
            if await app.runner.audit_refusal(identity, name, error, started):
                return ToolResult.failure(error)
            return ToolResult.failure(
                AppError(
                    ErrorCode.INTERNAL,
                    "The request was refused, but its audit record could not be saved.",
                )
            )

    mcp.add_tool(
        invoke,
        name=name.value,
        description=description,
        annotations=ToolAnnotations(
            read_only_hint=not (mutation or local_write),
            destructive_hint=destructive,
            idempotent_hint=True,
            open_world_hint=True,
        ),
        structured_output=True,
    )
    tool = mcp._tool_manager.get_tool(name.value)  # SDK 2.3 exposes this manager via MCPServer.
    if not isinstance(tool, Tool):
        raise RuntimeError("The registered MCP tool could not be retrieved.")
    tool.parameters = args_model.model_json_schema(by_alias=True)
    tool.fn_metadata.arg_model = _PermissiveArguments
