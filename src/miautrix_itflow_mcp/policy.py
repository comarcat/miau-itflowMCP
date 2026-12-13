"""Role and entity-scope authorization."""

from __future__ import annotations

from .config import Settings, SettingsSnapshot
from .errors import AppError, ErrorCode
from .models import MUTATIONS, Identity, Role, Scope, ToolName, role_allows
from .ports import ProjectRegistry
from .runtime import RuntimeSnapshot


class DefaultPolicy:
    """Apply ARCHITECTURE.md section 6 using ITFlow-read scope."""

    def __init__(
        self,
        settings: Settings | SettingsSnapshot | RuntimeSnapshot,
        projects: ProjectRegistry,
    ) -> None:
        self._settings = settings
        self._projects = projects

    def _current_settings(self) -> Settings:
        return (
            self._settings.current()
            if isinstance(self._settings, (SettingsSnapshot, RuntimeSnapshot))
            else self._settings
        )

    def authorize_tool(self, identity: Identity, tool: ToolName) -> None:
        settings = self._current_settings()
        if not role_allows(identity.role, tool) or (tool in MUTATIONS and settings.read_only):
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")

    def allows(self, identity: Identity, scope: Scope) -> bool:
        settings = self._current_settings()
        if (
            scope.client_id not in settings.allowed_client_ids
            or scope.client_id not in identity.client_ids
        ):
            return False
        project_id, ticket_id = scope.project_id, scope.ticket_id
        if project_id is None and ticket_id is None:
            return True
        created = project_id is not None and self._projects.is_created_by_mcp(project_id)
        if settings.allowed_project_ids is not None:
            if project_id is not None:
                if project_id not in settings.allowed_project_ids and not created:
                    return False
            elif ticket_id is None or ticket_id not in (identity.ticket_ids or frozenset()):
                return False
        restricted = identity.project_ids is not None or identity.ticket_ids is not None
        if restricted:
            if ticket_id is not None and ticket_id in (identity.ticket_ids or frozenset()):
                return True
            if project_id is not None and project_id in (identity.project_ids or frozenset()):
                return True
            return bool(created and identity.role in {Role.ORCHESTRATOR, Role.OWNER})
        return True

    def authorize_scope(self, identity: Identity, tool: ToolName, scope: Scope) -> None:
        del tool
        if not self.allows(identity, scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
