"""Output entities: the only fields that ever leave the MCP (frozen contract).

Every model is immutable, ignores undeclared input fields (``extra="ignore"``) and is
built from a raw ITFlow row with ``from_api``. Because only declared fields exist,
``ticket_url_key``, ``ticket_url``, client notes, fiscal data and approval link keys can
never be returned, even when ITFlow sends them (rules C-11, S-06).

Field names are ITFlow's own column names, so the mapping stays obvious. Neutral names
are used only for derived values: ``ticket_reference``, ``has_contact`` and
``document_text``.

Normalisation applied to every row:

* MySQL integers may arrive as ``int`` or ``str``; they become ``int``.
* Empty or zero dates (``""``, ``"0000-00-00"``) become ``None``. Dates stay strings in
  ITFlow's own format (``YYYY-MM-DD HH:MM:SS``, server local time, no zone), so they can
  be compared byte for byte for ``expected_updated_at``.
* For ``*_project_id`` and ``*_assigned_to`` style columns ITFlow uses ``0`` for
  "none"; it becomes ``None``. ``client_id`` is never normalised: ``0`` means internal.
* HTML fields become plain text (``text.from_itflow_html``).

Scope sources (what ITFlow actually returns):

* ``Project`` and ``Document``: own client column; a project is its own ``project_id``.
* ``Ticket``: ``ticket_client_id`` and ``ticket_project_id``.
* ``Task``, ``Approval`` and ``Reply``: ITFlow returns the ticket's client
  (``ticket_client_id``) but **not** the ticket's project (``tasks/read.php`` joins only
  ``ticket_prefix``, ``ticket_number``, ``ticket_client_id``; approvals carry only
  ``approval_task_id``). Their ``scope()`` therefore takes the parent ``Ticket``, which the
  caller must read from ``tickets/read.php``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError, model_validator

from .errors import AppError, ErrorCode
from .models import Scope
from .text import from_itflow_html


def _date(value: Any) -> Any:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.startswith("0000-00-00"):
        return None
    return text


def _zero_to_none(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        return None if int(value) == 0 else value
    except (TypeError, ValueError):
        return value  # let pydantic report the invalid value


def _flag(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        return value  # let pydantic report the invalid value


def _text(value: Any) -> Any:
    return None if value is None else from_itflow_html(str(value))


def _nullable_str(value: Any) -> Any:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


Date = Annotated[str | None, BeforeValidator(_date)]
"""ITFlow date or datetime string, or None when empty or zero."""

OptionalId = Annotated[int | None, BeforeValidator(_zero_to_none)]
"""ID where ITFlow uses 0 for "none"."""

Flag = Annotated[bool | None, BeforeValidator(_flag)]
"""MySQL tinyint/int used as a boolean (``0``/``1``, int or str)."""

PlainText = Annotated[str | None, BeforeValidator(_text)]
"""Text converted from ITFlow HTML."""

OptionalStr = Annotated[str | None, BeforeValidator(_nullable_str)]
"""String where an empty value means None."""


def as_itflow_id(value: Any) -> int | None:
    """Parse an ITFlow identifier, which a read answers as a string (ERR-054).

    Lives here, and not beside the comparison that needs it, because the same helper was
    written twice in two tool modules for the same defect class. A third copy is how the
    class comes back: compare an ITFlow id through this, or through a parsed entity.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _reference(prefix: Any, number: Any) -> str | None:
    if number is None or number == "":
        return None
    return f"{prefix or ''}{number}"


class _Entity(BaseModel):
    """Base for output entities."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    @classmethod
    def from_api(cls, row: Mapping[str, Any]) -> Self:
        """Build the entity from one raw ITFlow row.

        Raises:
            AppError: ``internal`` with a fixed message if the row does not have the
                expected shape. The offending values are never included.
        """
        try:
            return cls.model_validate(dict(row))
        except ValidationError:
            raise AppError(
                ErrorCode.INTERNAL, f"ITFlow returned an unexpected {cls.__name__} record."
            ) from None

    def to_data(self) -> dict[str, Any]:
        """Return the JSON-compatible dictionary that is safe to hand to an agent."""
        return self.model_dump(mode="json")


class Client(_Entity):
    """A client (``clients/read.php``). ``client_id`` 0 (internal) is not a row."""

    client_id: int
    client_name: str
    client_abbreviation: OptionalStr = None
    client_type: OptionalStr = None
    client_lead: Flag = None
    client_created_at: Date = None
    client_updated_at: Date = None
    client_archived_at: Date = None


class ProjectStats(_Entity):
    """Numbers ITFlow computes for one project (``stats`` in ``projects/read.php?project_id``)."""

    tickets: int = 0
    open: int = 0
    done: int = 0
    overdue: int = 0
    tasks: int = 0
    tasks_done: int = 0
    seconds: int = 0
    billable_seconds: int = 0
    unbilled_seconds: int = 0
    last_activity: Date = None


class ProjectPhaseStats(_Entity):
    """Numbers ITFlow computes for one phase.

    ITFlow counts only tickets per phase, so the task and activity figures of
    ``ProjectStats`` are absent here rather than zero.
    """

    tickets: int = 0
    open: int = 0
    done: int = 0
    overdue: int = 0
    seconds: int = 0
    billable_seconds: int = 0
    unbilled_seconds: int = 0


class ProjectPhase(_Entity):
    """A phase of a project (``phases`` in ``projects/read.php?project_id``).

    Phases are created and ordered in the ITFlow UI; there is no phases endpoint, so the
    MCP can read them here but never write them. ``project_phase_id`` is what
    ``create_work_package`` and ``update_work_package`` take as ``phase_id``.
    """

    project_phase_id: int
    project_phase_number: int | None = None
    project_phase_name: str = ""
    project_phase_start: Date = None
    project_phase_due: Date = None
    project_phase_budget_hours: float | None = None
    project_phase_completed_at: Date = None
    stats: ProjectPhaseStats | None = None

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if row.get("project_phase_budget_hours") in ("", None):
            row["project_phase_budget_hours"] = None
        if row.get("project_phase_name") is None:
            row["project_phase_name"] = ""
        return row


class Ticket(_Entity):
    """A ticket (``tickets/read.php``) or a ticket embedded in a project.

    ``ticket_project_id`` is required in the input row (``None`` after normalisation means
    "no project"); ``tickets/read.php`` always sends it and ``Project.from_api`` injects it
    into the tickets embedded in a project, so ``scope()`` is always exact.
    Fields that ITFlow omits in the embedded form (details, internal flag, contact...)
    are ``None``.
    """

    ticket_id: int
    ticket_reference: str | None = None
    ticket_subject: str
    ticket_details: PlainText = None
    ticket_priority: OptionalStr = None
    ticket_status: int | None = None
    ticket_status_name: OptionalStr = None
    ticket_client_id: int
    ticket_project_id: OptionalId
    ticket_project_phase_id: OptionalId = None
    ticket_assigned_to: OptionalId = None
    ticket_internal: Flag = None
    has_contact: bool | None = None
    has_ccs: bool | None = None
    ticket_billable: Flag = None
    ticket_created_at: Date = None
    ticket_updated_at: Date = None
    ticket_due_at: Date = None
    ticket_resolved_at: Date = None
    ticket_closed_at: Date = None
    ticket_archived_at: Date = None

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if "ticket_reference" not in row:
            row["ticket_reference"] = _reference(row.get("ticket_prefix"), row.get("ticket_number"))
        if "has_contact" not in row and "ticket_contact_id" in row:
            row["has_contact"] = _zero_to_none(row["ticket_contact_id"]) is not None
        if "has_ccs" not in row and "ticket_ccs" in row:
            ccs = row["ticket_ccs"]
            row["has_ccs"] = bool(ccs) if isinstance(ccs, list) else None
        return row

    @property
    def is_resolved(self) -> bool:
        """True if the ticket has a resolution date."""
        return self.ticket_resolved_at is not None

    @property
    def is_closed(self) -> bool:
        """True if the ticket is closed."""
        return self.ticket_closed_at is not None

    def scope(self) -> Scope:
        """Scope read from ITFlow: ticket client, ticket project (None if none), this ticket."""
        return Scope(
            client_id=self.ticket_client_id,
            project_id=self.ticket_project_id,
            ticket_id=self.ticket_id,
        )


class Project(_Entity):
    """A project (``projects/read.php``).

    ``tickets``, ``phases`` and ``stats`` are present only when read by ``project_id``.
    """

    project_id: int
    project_reference: str | None = None
    project_name: str
    project_description: PlainText = None
    project_start: Date = None
    project_due: Date = None
    project_budget_hours: float | None = None
    project_manager: OptionalId = None
    has_contact: bool | None = None
    project_client_id: int
    project_created_at: Date = None
    project_updated_at: Date = None
    project_completed_at: Date = None
    project_archived_at: Date = None
    tickets: tuple[Ticket, ...] = ()
    phases: tuple[ProjectPhase, ...] = ()
    stats: ProjectStats | None = None

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if "project_reference" not in row:
            row["project_reference"] = _reference(
                row.get("project_prefix"), row.get("project_number")
            )
        if "has_contact" not in row and "project_contact_id" in row:
            row["has_contact"] = _zero_to_none(row["project_contact_id"]) is not None
        if row.get("project_budget_hours") in ("", None):
            row["project_budget_hours"] = None
        embedded = row.get("tickets")
        if isinstance(embedded, list):
            row["tickets"] = [
                {**t, "ticket_project_id": row.get("project_id")}
                for t in embedded
                if isinstance(t, Mapping)
            ]
        return row

    def scope(self) -> Scope:
        """Scope read from ITFlow: project client and this project."""
        return Scope(client_id=self.project_client_id, project_id=self.project_id)


class Approval(_Entity):
    """An approval gate of a task. The approval link key is never read."""

    approval_id: int
    approval_scope: Literal["client", "internal"]
    approval_type: Literal["any", "technical", "billing", "specific"]
    approval_required_user_id: OptionalId = None
    approval_status: Literal["pending", "approved", "declined"]
    approval_created_by: int | None = None
    approval_approved_by: OptionalStr = None
    approval_task_id: int

    def scope(self, ticket: Ticket) -> Scope:
        """Scope of the approval: that of the ticket its task belongs to.

        The caller must pass the ticket that owns ``approval_task_id``; ITFlow does not
        return that link in the approval row.
        """
        return ticket.scope()


class Task(_Entity):
    """A ticket task (``tasks/read.php``), with its approvals."""

    task_id: int
    task_name: str
    task_status: OptionalStr = None
    task_order: int = 0
    task_completion_estimate: int = 0
    task_completed_at: Date = None
    task_completed_by: OptionalId = None
    task_created_at: Date = None
    task_updated_at: Date = None
    task_ticket_id: int
    ticket_reference: str | None = None
    ticket_client_id: int
    approvals: tuple[Approval, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if "ticket_reference" not in row:
            row["ticket_reference"] = _reference(row.get("ticket_prefix"), row.get("ticket_number"))
        return row

    @property
    def is_completed(self) -> bool:
        """True if the task has a completion date."""
        return self.task_completed_at is not None

    def scope(self, ticket: Ticket) -> Scope:
        """Scope of the task: that of its parent ticket.

        Raises:
            ValueError: if ``ticket`` is not the task's ticket or the clients differ.
        """
        if (
            ticket.ticket_id != self.task_ticket_id
            or ticket.ticket_client_id != self.ticket_client_id
        ):
            raise ValueError("ticket does not own this task")
        return ticket.scope()


class Reply(_Entity):
    """A ticket note or reply (``ticket_replies/read.php``).

    Recipient lists and sender addresses are never exposed.
    """

    ticket_reply_id: int
    ticket_reply: PlainText = None
    ticket_reply_type: str
    ticket_reply_emailed: Flag = None
    ticket_reply_time_worked: OptionalStr = None
    ticket_reply_created_at: Date = None
    ticket_reply_updated_at: Date = None
    ticket_reply_archived_at: Date = None
    ticket_reply_by: int | None = None
    ticket_reply_by_name: OptionalStr = None
    ticket_reply_ticket_id: int
    ticket_client_id: int

    def scope(self, ticket: Ticket) -> Scope:
        """Scope of the reply: that of its parent ticket.

        Raises:
            ValueError: if ``ticket`` is not the reply's ticket or the clients differ.
        """
        if (
            ticket.ticket_id != self.ticket_reply_ticket_id
            or ticket.ticket_client_id != self.ticket_client_id
        ):
            raise ValueError("ticket does not own this reply")
        return ticket.scope()


class Credential(_Entity):
    """Credential metadata safe for MCP output; secret columns are intentionally absent."""

    credential_id: int
    credential_name: str
    credential_description: PlainText = None
    credential_category: OptionalStr = None
    credential_uri: OptionalStr = None
    credential_uri_2: OptionalStr = None
    credential_username: OptionalStr = None
    has_otp: bool = False
    credential_favorite: bool = False
    credential_client_id: int
    credential_folder_id: OptionalId = None
    credential_created_at: Date = None
    credential_updated_at: Date = None
    credential_archived_at: Date = None
    credential_accessed_at: Date = None
    credential_password_changed_at: Date = None

    @model_validator(mode="before")
    @classmethod
    def _derive_has_otp(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        otp = row.pop("credential_otp_secret", None)
        row.pop("credential_password", None)
        row["has_otp"] = bool(otp) if "has_otp" not in row else row["has_otp"]
        return row

    def scope(self) -> Scope:
        """Scope read from ITFlow: the credential's client."""
        return Scope(client_id=self.credential_client_id)


class Document(_Entity):
    """A document (``documents/read.php``).

    ``document_text`` is the Markdown source when ITFlow has one, otherwise the HTML
    content converted to plain text. Raw HTML is never returned.
    """

    document_id: int
    document_name: str
    document_description: PlainText = None
    document_text: str = ""
    document_client_visible: Flag = None
    document_client_id: int
    document_created_at: Date = None
    document_updated_at: Date = None

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if "document_text" not in row:
            markdown = row.get("document_markdown")
            if isinstance(markdown, str) and markdown.strip():
                row["document_text"] = markdown
            else:
                row["document_text"] = from_itflow_html(row.get("document_content"))
        return row

    def scope(self) -> Scope:
        """Scope read from ITFlow: the document's client. Documents have no project or ticket."""
        return Scope(client_id=self.document_client_id)


class Contact(_Entity):
    """A client contact (``contacts/read.php``).

    Three columns ITFlow returns are **deliberately absent**, and their absence is the
    point of this model being a declared field list rather than a passthrough:

    * ``contact_pin`` is the contact's portal PIN. It is a credential; no read of this
      server returns a credential.
    * ``contact_notes`` is free operator text about a person. The project has never
      returned client notes (rule C-11), and a note field is exactly where somebody
      writes down a password or a medical detail.
    * ``contact_photo`` is a file path, which is of no use to an agent and is one more
      thing that could point outside ITFlow.
    """

    contact_id: int
    contact_name: str
    contact_title: OptionalStr = None
    contact_email: OptionalStr = None
    contact_department: OptionalStr = None
    contact_primary: Flag = None
    contact_important: Flag = None
    contact_billing: Flag = None
    contact_technical: Flag = None
    # Whether the contact receives ticket mail at all. An agent about to answer a
    # customer needs to know this; the address itself is already above.
    contact_ticket_emails: Flag = None
    contact_unsubscribed_at: Date = None
    contact_client_id: int
    contact_created_at: Date = None
    contact_updated_at: Date = None
    contact_archived_at: Date = None

    def scope(self) -> Scope:
        """Scope read from ITFlow: the contact's client."""
        return Scope(client_id=self.contact_client_id)


class Asset(_Entity):
    """A client asset (``assets/read.php``).

    ``asset_notes`` is absent for the same reason as ``contact_notes``: it is where an
    operator writes the thing nobody wanted an agent to read back. ``asset_photo`` and
    the invoice columns are absent because they are not support data.
    """

    asset_id: int
    asset_type: OptionalStr = None
    asset_name: str
    asset_description: PlainText = None
    asset_make: OptionalStr = None
    asset_model: OptionalStr = None
    asset_serial: OptionalStr = None
    asset_os: OptionalStr = None
    asset_status: OptionalStr = None
    asset_physical_location: OptionalStr = None
    asset_purchase_date: Date = None
    asset_warranty_expire: Date = None
    asset_install_date: Date = None
    asset_client_id: int
    asset_location_id: OptionalId = None
    asset_vendor_id: OptionalId = None
    asset_created_at: Date = None
    asset_updated_at: Date = None
    asset_archived_at: Date = None

    def scope(self) -> Scope:
        """Scope read from ITFlow: the asset's client."""
        return Scope(client_id=self.asset_client_id)


class Software(_Entity):
    """A client software record (``software/read.php``).

    ``software_key`` is **absent, and must stay absent**: it is the licence key, which is
    a secret ITFlow stores next to data that is not. A model that returned every column
    would hand licence keys to any reader with a client scope. ``software_notes`` is
    absent for the same reason as the other note fields.
    """

    software_id: int
    software_name: str
    software_description: PlainText = None
    software_version: OptionalStr = None
    software_type: OptionalStr = None
    software_license_type: OptionalStr = None
    software_seats: OptionalId = None
    software_purchase: Date = None
    software_expire: Date = None
    software_client_id: int
    software_vendor_id: OptionalId = None
    software_created_at: Date = None
    software_updated_at: Date = None
    software_archived_at: Date = None

    def scope(self) -> Scope:
        """Scope read from ITFlow: the software record's client."""
        return Scope(client_id=self.software_client_id)


class KbArticle(_Entity):
    """A knowledge-base article (``kb_articles/read.php``).

    An article belongs to **no single client**: it is shared with all of them, with some
    of them, or with none. The tool therefore supplies the client whose knowledge is
    being read and scopes the row to it; an article read with no client is internal
    knowledge and is scoped to client ``0``, which is how this project has always modelled
    something internal.

    ``kb_article_text`` is the Markdown source when the article was written in Markdown,
    otherwise the HTML converted to plain text, exactly as ``Document`` does it. The HTML
    itself never leaves. ``kb_article_public_url`` is **absent**: a public help-centre
    address is a customer-facing link, and no read of this server returns one.
    """

    kb_article_id: int
    kb_article_title: str
    kb_article_summary: PlainText = None
    kb_article_text: str = ""
    kb_article_category_id: OptionalId = None
    kb_article_category_name: OptionalStr = None
    kb_article_visibility: OptionalStr = None
    kb_article_all_clients: Flag = None
    kb_article_published_at: Date = None
    kb_article_reviewed_at: Date = None
    kb_article_next_review: Date = None
    kb_article_created_at: Date = None
    kb_article_updated_at: Date = None
    kb_article_archived_at: Date = None
    scope_client_id: int = 0

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        row = dict(data)
        if "kb_article_text" not in row:
            markdown = row.get("kb_article_markdown")
            if isinstance(markdown, str) and markdown.strip():
                row["kb_article_text"] = markdown
            else:
                row["kb_article_text"] = from_itflow_html(row.get("kb_article_content"))
        return row

    def scope(self) -> Scope:
        """The client this article was read on behalf of; ``0`` means internal knowledge."""
        return Scope(client_id=self.scope_client_id)


class Category(_Entity):
    """A picker value from Admin > Lists (``categories/read.php``).

    Reference data, not client data: the names, kinds and colours an administrator typed
    in. ``category_used`` and ``category_used_by`` are **absent**, and that is the whole
    reason this model exists rather than a passthrough -- a count of how many records hold
    a category is a count of a client's records, and this is the one listing with no
    client scope to filter it (``models.UNSCOPED_READS``).
    """

    category_id: int
    category_name: str
    category_description: PlainText = None
    category_type: OptionalStr = None
    category_color: OptionalStr = None
    category_icon: OptionalStr = None
    category_order: OptionalId = None
    category_archived_at: Date = None
