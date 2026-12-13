"""Entities expose only declared fields and normalise ITFlow rows."""

from __future__ import annotations

import pytest

from miautrix_itflow_mcp.entities import (
    Approval,
    Client,
    Document,
    Project,
    Reply,
    Task,
    Ticket,
)
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Scope

SECRET_URL = "https://itflow.example/guest/guest_view_ticket.php?ticket_id=1&url_key=ABC123"


def ticket_row(**over: object) -> dict[str, object]:
    row: dict[str, object] = {
        "ticket_id": "7",
        "ticket_prefix": "TCK-",
        "ticket_number": "101",
        "ticket_subject": "Subject",
        "ticket_details": "<p>Hello &amp; <b>bye</b></p><script>x()</script>",
        "ticket_priority": "High",
        "ticket_status": "2",
        "ticket_status_name": "Open",
        "ticket_client_id": "0",
        "ticket_project_id": "12",
        "ticket_assigned_to": "0",
        "ticket_internal": "1",
        "ticket_contact_id": "0",
        "ticket_billable": "0",
        "ticket_created_at": "2026-12-01 10:00:00",
        "ticket_updated_at": None,
        "ticket_resolved_at": "",
        "ticket_closed_at": "0000-00-00 00:00:00",
        "ticket_url_key": "SECRETKEY",
        "ticket_url": SECRET_URL,
        "ticket_ccs": [{"email": "x@example.com"}],
    }
    row.update(over)
    return row


def test_ticket_drops_url_fields_even_when_present() -> None:
    ticket = Ticket.from_api(ticket_row())
    dumped = ticket.to_data()
    for name in ("ticket_url_key", "ticket_url", "ticket_ccs", "ticket_contact_id"):
        assert name not in dumped
    assert "SECRETKEY" not in repr(dumped) and "url_key" not in repr(dumped)
    assert not hasattr(ticket, "ticket_url_key")


def test_ticket_normalisation() -> None:
    ticket = Ticket.from_api(ticket_row())
    assert ticket.ticket_id == 7 and ticket.ticket_client_id == 0
    assert ticket.ticket_reference == "TCK-101"
    assert ticket.ticket_details == "Hello & bye"
    assert ticket.ticket_project_id == 12
    assert ticket.ticket_assigned_to is None
    assert ticket.ticket_internal is True and ticket.has_contact is False
    assert ticket.ticket_resolved_at is None and ticket.ticket_closed_at is None
    assert not ticket.is_closed and not ticket.is_resolved


def test_ticket_scope_and_no_project() -> None:
    assert Ticket.from_api(ticket_row()).scope() == Scope(0, 12, 7)
    assert Ticket.from_api(ticket_row(ticket_project_id=0)).scope() == Scope(0, None, 7)


def test_ticket_without_project_column_is_rejected_not_guessed() -> None:
    row = ticket_row()
    del row["ticket_project_id"]
    with pytest.raises(AppError) as info:
        Ticket.from_api(row)
    assert info.value.code is ErrorCode.INTERNAL


def test_invalid_row_error_does_not_echo_values() -> None:
    with pytest.raises(AppError) as info:
        Ticket.from_api(ticket_row(ticket_id="not-a-number-SENTINEL"))
    assert "SENTINEL" not in str(info.value) and "SENTINEL" not in repr(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_project_with_embedded_tickets_and_stats() -> None:
    row = {
        "project_id": 3,
        "project_prefix": "PRJ-",
        "project_number": 12,
        "project_reference": "PRJ-12",
        "project_name": "P",
        "project_description": "d<br>e",
        "project_budget_hours": "12.50",
        "project_manager": 0,
        "project_contact_id": 5,
        "project_client_id": "4",
        "project_due": "",
        "tickets": [
            {
                "ticket_id": 9,
                "ticket_prefix": "T-",
                "ticket_number": 1,
                "ticket_subject": "s",
                "ticket_client_id": 4,
                "ticket_url_key": "K",
            }
        ],
        "stats": {"tickets": "1", "open": 1, "seconds": "60", "last_activity": None},
        "phases": [
            {
                "project_phase_id": "1",
                "project_phase_number": "2",
                "project_phase_name": "Build",
                "project_phase_budget_hours": "",
                "project_phase_completed_at": "0000-00-00 00:00:00",
                "project_phase_secret": "K",
                "stats": {"tickets": "1", "open": "1"},
            }
        ],
    }
    project = Project.from_api(row)
    assert project.scope() == Scope(4, 3, None)
    assert project.project_budget_hours == 12.5 and project.has_contact is True
    assert project.project_description == "d\ne" and project.project_due is None
    assert project.tickets[0].scope() == Scope(4, 3, 9)
    assert project.stats is not None and project.stats.seconds == 60
    phase = project.phases[0]
    assert phase.project_phase_id == 1 and phase.project_phase_number == 2
    assert phase.project_phase_name == "Build"
    assert phase.project_phase_budget_hours is None
    assert phase.project_phase_completed_at is None
    assert phase.stats is not None and phase.stats.tickets == 1
    dumped = project.to_data()
    assert "phases" in dumped
    assert "ticket_url_key" not in repr(dumped) and "project_phase_secret" not in repr(dumped)


def test_task_and_approval_scope_come_from_the_ticket() -> None:
    ticket = Ticket.from_api(ticket_row(ticket_client_id=4))
    task = Task.from_api(
        {
            "task_id": "1",
            "task_name": "t",
            "task_ticket_id": "7",
            "ticket_prefix": "T-",
            "ticket_number": 5,
            "ticket_client_id": "4",
            "task_completed_at": None,
            "approvals": [
                {
                    "approval_id": 1,
                    "approval_scope": "internal",
                    "approval_type": "specific",
                    "approval_required_user_id": "2",
                    "approval_status": "pending",
                    "approval_created_by": 2,
                    "approval_approved_by": None,
                    "approval_task_id": 1,
                    "approval_url_key": "APPROVALKEY",
                }
            ],
        }
    )
    assert task.scope(ticket) == Scope(4, 12, 7)
    assert task.approvals[0].scope(ticket) == Scope(4, 12, 7)
    assert not task.is_completed
    assert "APPROVALKEY" not in repr(task.to_data())
    other = Ticket.from_api(ticket_row(ticket_id=8, ticket_client_id=4))
    with pytest.raises(ValueError, match="does not own"):
        task.scope(other)


def test_approval_rejects_unknown_status() -> None:
    row = {
        "approval_id": 1,
        "approval_scope": "internal",
        "approval_type": "any",
        "approval_status": "maybe",
        "approval_task_id": 1,
    }
    with pytest.raises(AppError):
        Approval.from_api(row)


def test_reply_hides_recipients_and_checks_ticket() -> None:
    reply = Reply.from_api(
        {
            "ticket_reply_id": 1,
            "ticket_reply": "<p>note</p>",
            "ticket_reply_type": "Internal",
            "ticket_reply_emailed": None,
            "ticket_reply_emailed_to": '[{"email":"a@b.c"}]',
            "ticket_reply_from_email": "a@b.c",
            "ticket_reply_time_worked": "01:30:00",
            "ticket_reply_ticket_id": 7,
            "ticket_client_id": 0,
        }
    )
    dumped = reply.to_data()
    assert "ticket_reply_emailed_to" not in dumped and "ticket_reply_from_email" not in dumped
    assert reply.ticket_reply == "note"
    assert reply.scope(Ticket.from_api(ticket_row())) == Scope(0, 12, 7)
    with pytest.raises(ValueError, match="does not own"):
        reply.scope(Ticket.from_api(ticket_row(ticket_id=99)))


def test_document_text_prefers_markdown_and_never_returns_html() -> None:
    row = {
        "document_id": "2",
        "document_name": "Doc",
        "document_content": "<h1>T</h1><p>body</p>",
        "document_content_raw": "T body",
        "document_markdown": "# T\n\nbody",
        "document_client_visible": "0",
        "document_client_id": "0",
    }
    doc = Document.from_api(row)
    assert doc.document_text == "# T\n\nbody" and doc.document_client_visible is False
    assert doc.scope() == Scope(0)
    html_only = Document.from_api({**row, "document_markdown": None})
    assert html_only.document_text == "T\nbody"
    assert "document_content" not in doc.to_data() and "document_content_raw" not in doc.to_data()


def test_client_hides_notes_and_fiscal_data() -> None:
    client = Client.from_api(
        {
            "client_id": "12",
            "client_name": "Acme",
            "client_notes": "private",
            "client_tax_id_number": "B123",
            "client_lead": "0",
            "client_archived_at": None,
        }
    )
    dumped = client.to_data()
    assert client.client_id == 12 and "client_notes" not in dumped
    assert "client_tax_id_number" not in dumped


def test_entities_are_immutable() -> None:
    ticket = Ticket.from_api(ticket_row())
    with pytest.raises(ValueError, match="frozen"):
        ticket.ticket_subject = "x"  # type: ignore[misc]
