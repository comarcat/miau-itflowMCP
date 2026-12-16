"""Role and entity-scope authorization."""

from __future__ import annotations

from .config import Settings, SettingsSnapshot
from .errors import AppError, ErrorCode
from .models import LOCAL_WRITES, MUTATIONS, Identity, Role, Scope, ToolName, identity_allows
from .ports import ProjectRegistry
from .runtime import RuntimeSnapshot


class DefaultPolicy:
    """Apply ARCHITECTURE.md section 6 using ITFlow-read scope."""

    _GLOBAL_KB_TOOLS = frozenset(
        {
            ToolName.CREATE_KB_ARTICLE,
            ToolName.UPDATE_KB_ARTICLE,
            ToolName.ARCHIVE_KB_ARTICLE,
            ToolName.UNARCHIVE_KB_ARTICLE,
        }
    )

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
        # identity_allows, not role_allows: since 1.7 an identity can carry its own
        # per-tool lists, and those can only narrow what the role grants (I07). The
        # message stays the same for every reason, so a caller cannot enumerate which
        # of role, allowlist, denial or read-only mode stopped it.
        changes_something = tool in MUTATIONS or tool in LOCAL_WRITES
        if not identity_allows(identity, tool) or (changes_something and settings.read_only):
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")

    def allows(self, identity: Identity, scope: Scope) -> bool:
        settings = self._current_settings()
        if scope.credential_id is not None and (
            (scope.client_id, scope.credential_id) not in identity.allowed_credential_scopes
        ):
            return False
        # Global KB visibility is tool-specific and requires an explicit identity grant.
        # Listing filtering has no ToolName, so it must never widen a global scope.
        if scope.global_scope:
            return False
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
            # The MCP-created exception is for an identity that writes ``project_ids = []``:
            # "I claim no project of my own, give me what this server creates". It must not
            # widen an identity that names its projects, or an explicit allowlist stops
            # meaning anything the moment this MCP creates one project. That is not
            # hypothetical: in production `claude-mail` (project_ids = [2]) read every
            # ticket of project 1 and passed write authorization on one, because the MCP had
            # created project 1 (ERR-058).
            #
            # ``None`` and ``[]`` are different on purpose. ``None`` is "no project
            # restriction stated", and an identity restricted only by ``ticket_ids`` has it,
            # so the exception must not fire there either: ARCHITECTURE.md point 4 always
            # said such an identity does not see whole projects, and now the code agrees.
            names_no_project = identity.project_ids is not None and not identity.project_ids
            if not names_no_project:
                return False
            return bool(created and identity.role in {Role.ORCHESTRATOR, Role.OWNER})
        return True

    def authorize_scope(self, identity: Identity, tool: ToolName, scope: Scope) -> None:
        if scope.global_scope:
            if (
                tool not in self._GLOBAL_KB_TOOLS
                or identity.allowed_tools is None
                or tool not in identity.allowed_tools
                or tool in identity.denied_tools
                or not identity_allows(identity, tool)
            ):
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            return
        if not self.allows(identity, scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")

    def authorize_public_reply(
        self,
        identity: Identity,
        scope: Scope,
        *,
        globally_enabled: bool,
        permission_enabled: bool,
        allowed_client_ids: frozenset[int],
    ) -> None:
        """Check the future public reply gate without adding an MCP tool or sender."""
        if not globally_enabled or not permission_enabled:
            raise AppError(ErrorCode.FORBIDDEN, "This operation is not permitted.")
        if not self.allows(identity, scope):
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
        if allowed_client_ids and scope.client_id not in allowed_client_ids:
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
