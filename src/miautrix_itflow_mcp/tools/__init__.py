"""Shared strict MCP tool registration helpers for all tool modules."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, ValidationError

from ..errors import AppError, ErrorCode
from ..models import MUTATIONS, ToolName, ToolResult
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
    del app  # Handlers close over the application context in their owning module.
    if not isinstance(name, ToolName):
        raise ValueError("unknown tool name")
    if mcp._tool_manager.get_tool(name.value) is not None:
        raise ValueError(f"tool {name.value!r} is already registered")
    if args_model.model_config.get("extra") != "forbid":
        raise TypeError("tool argument models must forbid extra fields")
    mutation = name in MUTATIONS
    if mutation and "operation_id" not in args_model.model_fields:
        raise TypeError("mutating tool argument models must require operation_id")
    if not mutation and destructive:
        raise TypeError("read-only tools cannot be marked destructive")

    async def invoke(**arguments: Any) -> ToolResult:
        try:
            parsed = args_model.model_validate(arguments)
        except (ValidationError, TypeError, ValueError):
            return ToolResult.failure(AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments."))
        try:
            return await handler(parsed)
        except AppError as exc:
            return ToolResult.failure(exc)
        except Exception as exc:
            logger.error("Tool %s failed unexpectedly (%s).", name.value, type(exc).__name__)
            return ToolResult.failure(
                AppError(ErrorCode.INTERNAL, "The request could not be completed.")
            )

    mcp.add_tool(
        invoke,
        name=name.value,
        description=description,
        annotations=ToolAnnotations(
            read_only_hint=not mutation,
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
