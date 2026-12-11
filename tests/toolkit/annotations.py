"""One table of the MCP annotations every tool must publish.

ARCHITECTURE.md does not state the destructive hint of any tool, so this table follows the
only written rule, the docstring of ``register_tool`` (``tools/__init__.py``): destructive
is true for mutation tools that update or resolve existing records; creation and
append-only tools, and every read, are false. ``None`` means the rule does not decide and
the value is not checked (``apply_project_template`` adds tickets to an existing project).
Change a value here only together with that rule or with ARCHITECTURE.md.
"""

from __future__ import annotations

EXPECTED_DESTRUCTIVE: dict[str, bool | None] = {
    "itflow_health": False,
    "list_clients": False,
    "list_projects": False,
    "get_project": False,
    "list_project_tickets": False,
    "get_project_status": False,
    "create_project": False,
    "update_project": True,
    "apply_project_template": None,
    "get_ticket": False,
    "create_work_package": False,
    "update_work_package": True,
    "resolve_work_package": True,
    "list_tasks": False,
    "get_approval_status": False,
    "create_task": False,
    "update_task": True,
    "complete_task": True,
    "add_internal_note": False,
    "log_work": False,
    "report_blocker": False,
    "request_approval": False,
    "list_documents": False,
    "create_document": False,
    "update_document": True,
    "prepare_project_closure": False,
}
