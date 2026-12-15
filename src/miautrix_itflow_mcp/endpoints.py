"""Closed list of ITFlow API endpoints the MCP may call.

Values are paths relative to ``{ITFLOW_BASE_URL}/api/v1/``. Credentials may be read
and created or updated in phase 1.2; the client supplies the decrypt password in the
request body, and credential output entities discard secrets. There is deliberately
no member for ``task_approvals/approve.php``, deletion, closing, billing, or
``ticket_replies/update.php``. Project archive and KB archive/unarchive are the only
archival routes.
"""

from __future__ import annotations

from enum import StrEnum


class ReadEndpoint(StrEnum):
    """Endpoints called with GET."""

    CLIENTS = "clients/read.php"
    PROJECTS = "projects/read.php"
    TICKETS = "tickets/read.php"
    TASKS = "tasks/read.php"
    TICKET_REPLIES = "ticket_replies/read.php"
    DOCUMENTS = "documents/read.php"
    CREDENTIALS = "credentials/read.php"
    # 1.9. Service-desk context an agent needs to understand a ticket: who the client's
    # people are, what hardware the ticket is about and what is licensed. All three are
    # GET-only here; nothing in 1.9 writes a contact, an asset or a software record.
    CONTACTS = "contacts/read.php"
    ASSETS = "assets/read.php"
    SOFTWARE = "software/read.php"
    # 1.9. Knowledge an agent may quote, and the picker values that classify a ticket.
    # Categories are read-only in ITFlow itself: they are created in Admin > Lists.
    KB_ARTICLES = "kb_articles/read.php"
    CATEGORIES = "categories/read.php"


class WriteEndpoint(StrEnum):
    """Endpoints called with POST and a JSON body. A POST is never retried."""

    PROJECTS_CREATE = "projects/create.php"
    PROJECTS_UPDATE = "projects/update.php"
    PROJECTS_APPLY_TEMPLATE = "projects/apply_template.php"
    # 1.8. ITFlow also exposes complete.php, reopen.php and delete.php; none of the three
    # is here, and that is a decision, not an oversight. Completing a project is closing
    # it and reopening undoes a closure -- both belong to the owner (D-62, D-67) -- and
    # deleting is irreversible, which no version of the roadmap asks for.
    PROJECTS_ARCHIVE = "projects/archive.php"
    PROJECTS_UNARCHIVE = "projects/unarchive.php"
    TICKETS_CREATE = "tickets/create.php"
    TICKETS_UPDATE = "tickets/update.php"
    TICKETS_RESOLVE = "tickets/resolve.php"
    TASKS_CREATE = "tasks/create.php"
    TASKS_UPDATE = "tasks/update.php"
    TASKS_COMPLETE = "tasks/complete.php"
    TICKET_REPLIES_CREATE = "ticket_replies/create.php"
    TASK_APPROVALS_CREATE = "task_approvals/create.php"
    DOCUMENTS_CREATE = "documents/create.php"
    DOCUMENTS_UPDATE = "documents/update.php"
    CREDENTIALS_CREATE = "credentials/create.php"
    CREDENTIALS_UPDATE = "credentials/update.php"
    KB_ARTICLES_CREATE = "kb_articles/create.php"
    KB_ARTICLES_UPDATE = "kb_articles/update.php"
    KB_ARTICLES_ARCHIVE = "kb_articles/archive.php"
    KB_ARTICLES_UNARCHIVE = "kb_articles/unarchive.php"
