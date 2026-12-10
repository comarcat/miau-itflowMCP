"""Shared strict MCP tool registration helpers for all tool modules."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, ValidationError

from ..errors import AppError, ErrorCode
from ..models import MUTATIONS, ToolName, ToolResult
from ..ports import AppContext

ArgsT = TypeVar("ArgsT", bound=BaseModel)
Handler = Callable[[ArgsT], Awaitable[ToolResult]]


def register_tool(
    mcp: MCPServer,
    app: AppContext,
    name: ToolName,
    args_model: type[ArgsT],
    handler: Handler[ArgsT],
    *,
    description: str,
) -> None:
    """Register strict arguments and a structured ``ToolResult`` response.

    Each argument model must set ``ConfigDict(extra="forbid")``. SDK annotations report
    reads and mutations from the frozen ``MUTATIONS`` set; idempotence is conservatively
    false because retry safety is handled by the operation runner. Validation errors are
    intentionally generic and never include submitted values.
    """
    del app  # Handlers close over the application context in their owning module.
    if args_model.model_config.get("extra") != "forbid":
        raise TypeError("tool argument models must forbid extra fields")

    async def invoke(**arguments: Any) -> ToolResult:
        try:
            parsed = args_model.model_validate(arguments)
        except (ValidationError, TypeError, ValueError):
            return ToolResult.failure(AppError(ErrorCode.INVALID_INPUT, "Invalid tool arguments."))
        try:
            return await handler(parsed)
        except AppError as exc:
            return ToolResult.failure(exc)
        except Exception:
            return ToolResult.failure(
                AppError(ErrorCode.INTERNAL, "The request could not be completed.")
            )

    mutation = name in MUTATIONS
    mcp.add_tool(
        invoke,
        name=name.value,
        description=description,
        annotations=ToolAnnotations(
            readOnlyHint=not mutation,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=True,
        ),
        structured_output=True,
    )
