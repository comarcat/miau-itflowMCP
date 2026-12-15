"""One table of the MCP annotations every tool must publish.

The rule is in docs/ARCHITECTURE.md (section on tools) and in ``register_tool``: destructive
is true for tools that update, complete or resolve existing records, and for
``apply_project_template``, which raises many tickets at once and cannot be undone here.
Creation and append-only tools, and every read, are false. Change both together.
"""

from __future__ import annotations

EXPECTED_DESTRUCTIVE: dict[str, bool] = {
    "itflow_health": False,
    "list_clients": False,
    "list_projects": False,
    "get_project": False,
    "list_project_tickets": False,
    "get_project_status": False,
    "get_project_wbs": False,
    "archive_project": True,
    "unarchive_project": True,
    "create_project": False,
    "update_project": True,
    "apply_project_template": True,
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
    "list_credentials": False,
    "list_contacts": False,
    "list_assets": False,
    "list_software": False,
    "list_kb_articles": False,
    "list_categories": False,
    "create_kb_article": False,
    "update_kb_article": True,
    "archive_kb_article": True,
    "unarchive_kb_article": True,
    "send_public_reply": False,
    "create_credential": False,
    "update_credential": True,
    # 1.11 coordination. Nothing in ITFlow changes, and a claim replaces nothing that was
    # there before, so none of them is destructive; they are not reads either (see
    # LOCAL_WRITES), which is why read_only_hint is false for the three that write.
    "claim_work_package": False,
    "release_work_package": False,
    "handover_work_package": False,
    "list_work_claims": False,
}
