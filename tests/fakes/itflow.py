"""Stateful fake for the ITFlow 26.12.9 MCP endpoint allowlist.

Behavior comments cite the read-only ITFlow source tree.
"""

from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint

TABLES = {
    ReadEndpoint.CLIENTS: "clients",
    ReadEndpoint.PROJECTS: "projects",
    ReadEndpoint.TICKETS: "tickets",
    ReadEndpoint.TASKS: "tasks",
    ReadEndpoint.TICKET_REPLIES: "ticket_replies",
    ReadEndpoint.DOCUMENTS: "documents",
}
KEYS = {
    "clients": "client_id",
    "projects": "project_id",
    "tickets": "ticket_id",
    "tasks": "task_id",
    "task_approvals": "approval_id",
    "project_phases": "project_phase_id",
    "ticket_replies": "ticket_reply_id",
    "documents": "document_id",
}
SCOPE = {
    "clients": "client_id",
    "projects": "project_client_id",
    "tickets": "ticket_client_id",
    "tasks": "ticket_client_id",
    "task_approvals": "ticket_client_id",
    "ticket_replies": "ticket_client_id",
    "documents": "document_client_id",
}
ENDPOINTS = {e.value for e in (*ReadEndpoint, *WriteEndpoint)}
CREATE_FAILURE = (
    "Auth success but insert query failed, ensure ALL required variables are provided "
    "(and aren't duplicates where applicable) and database schema is up-to-date. "
    "Turn on error logging and look for 'undefined index'."
)
UPDATE_FAILURE = (
    "Auth success but update query failed/returned no results. Ensure ALL required variables "
    "are provided and database schema is up-to-date. Most likely cause: non-existent module ID "
    "(i.e. bad contact ID/ticket ID/etc) or no rows changed."
)
FAULTS = {
    "connect_timeout",
    "read_timeout",
    "429",
    "401",
    "403",
    "404",
    "3xx",
    "5xx",
    "invalid_json",
    *(f"cloudflare_{n}" for n in [403, 503, *range(520, 527)]),
}


class FakeITFlow:
    """In-memory API. Unknown paths/verbs/auth fail just as the HTTP API does."""

    def __init__(
        self,
        *,
        api_key: str = "fake-test-key",
        permission_mode: bool = False,
        sms_enabled: bool = True,
        client_notifications_enabled: bool = True,
        first_response_status_mode: int = 2,
    ) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.requests: list[dict[str, Any]] = []
        self.customer_events: list[dict[str, Any]] = []
        self.api_key = api_key
        self.permission_mode = permission_mode
        self.sms_enabled = sms_enabled
        self.client_notifications_enabled = client_notifications_enabled
        self.first_response_status_mode = first_response_status_mode
        self.today = "2026-12-10"
        self.ids: dict[str, int] = defaultdict(int)
        self.calls: dict[str, int] = defaultdict(int)
        self.faults: list[tuple[str, int, str]] = []
        self.project_templates = {1: 1}
        self.ticket_templates = {1}
        self.active_users = {1, 2}
        self.active_statuses = {1, 2, 3, 4, 5}
        self.app = Starlette(
            routes=[
                Route(
                    "/api/v1/{path:path}",
                    self.handle,
                    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                )
            ]
        )

    def seed(self, table: str, **values: Any) -> dict[str, Any]:
        if table not in KEYS:
            raise ValueError(f"Unknown table: {table}")
        row = deepcopy(values)
        key = KEYS[table]
        iid = _intval(row.get(key, 0))
        if iid <= 0:
            self.ids[table] += 1
            iid = self.ids[table]
        self.ids[table] = max(iid, self.ids[table])
        row[key] = iid
        self.rows[table].append(row)
        return row

    def seed_project(self, **v: Any) -> dict[str, Any]:
        return self.seed(
            "projects", **{"project_name": "Fixture Project", "project_client_id": 0, **v}
        )

    def seed_ticket(self, **v: Any) -> dict[str, Any]:
        return self.seed(
            "tickets",
            **{
                "ticket_subject": "Fixture ticket",
                "ticket_client_id": 0,
                "ticket_status": 1,
                "ticket_url_key": "fake-url-key",
                **v,
            },
        )

    def seed_task(self, **v: Any) -> dict[str, Any]:
        return self.seed("tasks", **{"task_name": "Fixture task", **v})

    def seed_project_template(self, template_id: int, *, ticket_count: int = 1) -> None:
        self.project_templates[template_id] = ticket_count

    def inject_fault(
        self, endpoint: str | ReadEndpoint | WriteEndpoint, fault: str, *, nth: int = 1
    ) -> None:
        path = str(endpoint)
        if path not in ENDPOINTS:
            raise ValueError(f"Unknown endpoint: {path}")
        if fault not in FAULTS:
            raise ValueError(f"Unknown fault: {fault}")
        if nth < 1:
            raise ValueError("nth must be positive")
        self.faults.append((path, self.calls[path] + nth, fault))

    def _need(self, table: str, key: str, value: Any) -> dict[str, Any]:
        row = self._find(table, key, _intval(value))
        if row is None:
            raise KeyError(f"Unknown {table} id {_intval(value)}")
        return row

    def human_approve(self, approval_id: Any, *, declined: bool = False) -> None:
        row = self._need("task_approvals", "approval_id", approval_id)
        row.update(
            approval_status="declined" if declined else "approved",
            approval_approved_by=1,
        )

    def human_change_ticket(self, ticket_id: Any, **changes: Any) -> None:
        row = self._need("tickets", "ticket_id", ticket_id)
        row.update(changes)
        row["ticket_updated_at"] = "2026-01-02 12:00:00"

    def human_close_ticket(self, ticket_id: Any) -> None:
        self._need("tickets", "ticket_id", ticket_id).update(
            ticket_status=5,
            ticket_closed_at="2026-01-02 12:00:00",
            ticket_updated_at="2026-01-02 12:00:00",
        )

    async def handle(self, request: Request) -> Response:
        path = request.path_params["path"]
        known = path in ENDPOINTS
        method = "GET" if path in {e.value for e in ReadEndpoint} else "POST"
        headers = dict(request.headers)
        if "x-api-key" in headers:
            headers["x-api-key"] = "[REDACTED]"
        body = {}
        if request.method == "POST" and request.headers.get("content-type", "").startswith(
            "application/json"
        ):
            try:
                body = await request.json()
            except Exception:
                body = {}
        params = dict(request.query_params)
        self.requests.append(
            {
                "method": request.method,
                "path": path,
                "params": params,
                "body": deepcopy(body) if isinstance(body, dict) else {},
                "headers": headers,
            }
        )
        if not known:
            return JSONResponse({"success": "False", "message": "Not found"}, status_code=404)
        if request.method != method:
            return JSONResponse(
                {"success": "False", "message": "Method not allowed"}, status_code=405
            )
        if request.headers.get("x-api-key") != self.api_key:
            return JSONResponse({"success": "False", "message": "Unauthorized"}, status_code=401)
        if self.permission_mode:
            return JSONResponse({"success": "False", "message": "Forbidden"}, status_code=403)
        self.calls[path] += 1
        fault = next((f for ep, n, f in self.faults if ep == path and n == self.calls[path]), None)
        if fault:
            self.faults.remove((path, self.calls[path], fault))
            response = self._fault(fault, request)
            if response:
                return response
        if method == "GET":
            result, status = self._read(ReadEndpoint(path), params)
        else:
            result, status = self._write(
                WriteEndpoint(path), body if isinstance(body, dict) else {}
            )
        if fault == "read_timeout":
            raise httpx.ReadTimeout("fake read timeout", request=request)
        return JSONResponse(result, status_code=status)

    def _fault(self, fault: str, request: Request) -> Response | None:
        if fault == "connect_timeout":
            raise httpx.ConnectTimeout("fake connect timeout", request=request)
        if fault == "read_timeout":
            return None
        if fault == "429":
            return JSONResponse(
                {"success": "False", "message": "Rate limited"},
                status_code=429,
                headers={"Retry-After": "30"},
            )
        if fault in {"401", "403", "404"}:
            return JSONResponse({"success": "False", "message": "Rejected"}, status_code=int(fault))
        if fault == "3xx":
            return Response(status_code=302, headers={"Location": "/login"})
        if fault == "5xx":
            return JSONResponse({"success": "False", "message": "Unavailable"}, status_code=503)
        if fault == "invalid_json":
            return Response("{", media_type="application/json")
        if fault.startswith("cloudflare_"):
            return HTMLResponse(
                "<html>Cloudflare challenge</html>", status_code=int(fault.split("_")[1])
            )
        return None

    def _read(self, e: ReadEndpoint, p: dict[str, str]) -> tuple[dict[str, Any], int]:
        table = TABLES[e]
        rows = deepcopy(self.rows[table])
        key = KEYS[table]
        if table == "tasks":
            if "task_id" not in p and "ticket_id" not in p:
                return {
                    "success": "False",
                    "message": "tasks/read.php needs ticket_id or task_id.",
                }, 400
            if "task_id" in p:
                iid = _intval(p["task_id"])
                rows = [r for r in rows if _intval(r.get("task_id")) == iid]
            else:
                iid = _intval(p["ticket_id"])
                rows = [
                    r
                    for r in rows
                    if _intval(r.get("task_ticket_id")) == iid or _intval(r.get("task_id")) == iid
                ]
            # tasks/read.php:42-47 joins approvals at read time; never stores a snapshot in a task.
            rows = [
                {
                    **r,
                    "ticket_client_id": (
                        self._find("tickets", "ticket_id", _intval(r.get("task_ticket_id"))) or {}
                    ).get("ticket_client_id", 0),
                    "approvals": [
                        deepcopy(a)
                        for a in self.rows["task_approvals"]
                        if _intval(a.get("approval_task_id")) == _intval(r.get("task_id"))
                    ],
                }
                for r in rows
            ]
            if "client_id" in p:
                cid = _intval(p["client_id"])
                rows = [r for r in rows if _intval(r.get("ticket_client_id", 0)) == cid]
        elif key in p:
            iid = _intval(p[key])
            rows = [r for r in rows if _intval(r.get(key)) == iid]
        if table in {"clients", "projects", "tickets", "documents"} and "client_id" in p:
            cid = _intval(p["client_id"])
            rows = [r for r in rows if _intval(r.get(SCOPE[table], 0)) == cid]
        if table == "ticket_replies":
            rows = [
                {
                    **r,
                    "ticket_client_id": (
                        self._find("tickets", "ticket_id", _intval(r.get("ticket_reply_ticket_id")))
                        or {}
                    ).get("ticket_client_id", r.get("ticket_client_id", 0)),
                }
                for r in rows
                if self._find("tickets", "ticket_id", _intval(r.get("ticket_reply_ticket_id")))
            ]
            if "client_id" in p:
                cid = _intval(p["client_id"])
                rows = [r for r in rows if _intval(r.get("ticket_client_id", 0)) == cid]
            if "ticket_id" in p:
                rows = [
                    r
                    for r in rows
                    if _intval(r.get("ticket_reply_ticket_id")) == _intval(p["ticket_id"])
                ]
            if "type" in p:
                rows = [r for r in rows if r.get("ticket_reply_type") == p["type"]]
            if not _intval(p.get("include_archived", 0)):
                rows = [r for r in rows if not r.get("ticket_reply_archived_at")]
        if table == "documents":
            rows = [r for r in rows if not r.get("document_archived_at")]
        if table == "projects" and "project_id" in p and rows:
            rows = [self._project_detail(rows[0])]
        if table == "projects":
            for row in rows:
                row.setdefault("project_reference", f"PRJ-{row.get('project_id')}")
        if table == "tickets":
            for row in rows:
                row.setdefault("ticket_url_key", f"fixture-url-{row.get('ticket_id')}")
        if table == "tickets" and "ticket_id" in p:
            for row in rows:
                row["ticket_status_name"] = row.get("ticket_status_name") or self._status(
                    _intval(row.get("ticket_status"))
                )
        if table != "tasks":
            limit = max(0, _intval(p.get("limit", 50)))
            offset = max(0, _intval(p.get("offset", 0)))
            rows = rows[offset : offset + limit]
        output = deepcopy(rows)
        return (
            (
                {
                    "success": "False",
                    "message": "No resource (for this client and company) with the specified "
                    "parameter(s).",
                },
                200,
            )
            if not output
            else ({"success": "True", "count": len(output), "data": output}, 200)
        )

    def _project_detail(self, p: dict[str, Any]) -> dict[str, Any]:
        # projects/read.php:26-46 and functions/project.php:351-399 build this nested view.
        row = deepcopy(p)
        pid = _intval(p["project_id"])
        tickets = [
            {
                key: deepcopy(t[key])
                for key in (
                    "ticket_id",
                    "ticket_prefix",
                    "ticket_number",
                    "ticket_subject",
                    "ticket_status",
                    "ticket_status_name",
                    "ticket_priority",
                    "ticket_assigned_to",
                    "ticket_due_at",
                    "ticket_resolved_at",
                    "ticket_closed_at",
                    "ticket_client_id",
                    "ticket_project_phase_id",
                )
                if key in t
            }
            for t in self.rows["tickets"]
            if _intval(t.get("ticket_project_id")) == pid and not t.get("ticket_archived_at")
        ]
        for ticket in tickets:
            ticket.setdefault(
                "ticket_status_name", self._status(_intval(ticket.get("ticket_status")))
            )
            ticket.setdefault("ticket_project_phase_id", 0)
        tasks = [
            t
            for t in self.rows["tasks"]
            if any(_intval(t.get("task_ticket_id")) == _intval(k["ticket_id"]) for k in tickets)
        ]
        row["tickets"] = tickets
        all_phases = sorted(
            [
                x
                for x in self.rows["project_phases"]
                if _intval(x.get("project_phase_project_id")) == pid
            ],
            key=lambda x: (
                _intval(x.get("project_phase_order", 0)),
                _intval(x.get("project_phase_id", 0)),
            ),
        )
        row["phases"] = []
        for number, phase in enumerate(all_phases, 1):
            phase_id = _intval(phase.get("project_phase_id"))
            phase_tickets = [
                t
                for t in self.rows["tickets"]
                if _intval(t.get("ticket_project_id")) == pid
                and _intval(t.get("ticket_project_phase_id", 0)) == phase_id
                and not t.get("ticket_archived_at")
            ]
            phase_stats = self._project_stats(phase_tickets, [])
            phase_stats.pop("tasks", None)
            phase_stats.pop("tasks_done", None)
            phase_stats.pop("last_activity", None)
            row["phases"].append(
                {
                    "project_phase_id": phase_id,
                    "project_phase_number": _intval(
                        phase.get("number", phase.get("project_phase_number", number))
                    ),
                    "project_phase_name": phase.get("project_phase_name", ""),
                    "project_phase_start": phase.get("project_phase_start"),
                    "project_phase_due": phase.get("project_phase_due"),
                    "project_phase_budget_hours": phase.get("project_phase_budget_hours"),
                    "project_phase_completed_at": phase.get("project_phase_completed_at"),
                    "stats": phase_stats,
                }
            )
        row["stats"] = self._project_stats(tickets, tasks)
        return row

    def _project_stats(
        self, tickets: list[dict[str, Any]], tasks: list[dict[str, Any]]
    ) -> dict[str, Any]:
        ticket_ids = {_intval(t.get("ticket_id")) for t in tickets}
        open_tickets = [
            t for t in tickets if not t.get("ticket_resolved_at") and not t.get("ticket_closed_at")
        ]
        replies = [
            r
            for r in self.rows["ticket_replies"]
            if _intval(r.get("ticket_reply_ticket_id")) in ticket_ids
            and not r.get("ticket_reply_archived_at")
        ]

        def seconds(reply: dict[str, Any]) -> int:
            match = re.fullmatch(
                r"(\d{1,3}):([0-5]\d):([0-5]\d)",
                str(reply.get("ticket_reply_time_worked", "00:00:00")),
            )
            return int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) if match else 0

        total_seconds = sum(seconds(r) for r in replies)
        billable_ids = {
            _intval(t.get("ticket_id"))
            for t in tickets
            if _intval(t.get("ticket_billable", 0)) == 1
        }
        unbilled_ids = {
            _intval(t.get("ticket_id"))
            for t in tickets
            if _intval(t.get("ticket_billable", 0)) == 1
            and not _intval(t.get("ticket_invoice_id", 0))
        }
        billable_seconds = sum(
            seconds(r) for r in replies if _intval(r.get("ticket_reply_ticket_id")) in billable_ids
        )
        activity = [
            str(t.get("ticket_updated_at") or t.get("ticket_created_at"))
            for t in tickets
            if t.get("ticket_updated_at") or t.get("ticket_created_at")
        ]
        return {
            "tickets": len(tickets),
            "open": len(open_tickets),
            "done": len(tickets) - len(open_tickets),
            "overdue": sum(
                bool(t.get("ticket_due_at")) and str(t["ticket_due_at"])[:10] < self.today
                for t in open_tickets
            ),
            "tasks": len(tasks),
            "tasks_done": sum(bool(t.get("task_completed_at")) for t in tasks),
            "seconds": total_seconds,
            "billable_seconds": billable_seconds,
            "unbilled_seconds": sum(
                seconds(r)
                for r in replies
                if _intval(r.get("ticket_reply_ticket_id")) in unbilled_ids
            ),
            "last_activity": max(activity) if activity else None,
        }

    @staticmethod
    def _status(i: int) -> str:
        return {1: "New", 2: "Open", 3: "In Progress", 4: "Resolved", 5: "Closed"}.get(i, "Unknown")

    def _write(self, e: WriteEndpoint, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # Kept one handler per PHP file so contract changes remain visible.
        handlers = {
            WriteEndpoint.PROJECTS_CREATE: self._projects_create,
            WriteEndpoint.PROJECTS_UPDATE: self._projects_update,
            WriteEndpoint.PROJECTS_APPLY_TEMPLATE: self._projects_apply_template,
            WriteEndpoint.TICKETS_CREATE: self._tickets_create,
            WriteEndpoint.TICKETS_UPDATE: self._tickets_update,
            WriteEndpoint.TICKETS_RESOLVE: self._tickets_resolve,
            WriteEndpoint.TASKS_CREATE: self._tasks_create,
            WriteEndpoint.TASKS_UPDATE: self._tasks_update,
            WriteEndpoint.TASKS_COMPLETE: self._tasks_complete,
            WriteEndpoint.TASK_APPROVALS_CREATE: self._approvals_create,
            WriteEndpoint.TICKET_REPLIES_CREATE: self._replies_create,
            WriteEndpoint.DOCUMENTS_CREATE: self._documents_create,
            WriteEndpoint.DOCUMENTS_UPDATE: self._documents_update,
        }
        return handlers[e](b)

    def _projects_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # projects/create.php:33-70 validates the client/template and stores project_client_id;
        # lines 83-85 return project_reference and tickets_raised.
        name = str(b.get("project_name", ""))
        cid = _intval(b.get("client_id", 0))
        template = _intval(b.get("project_template_id", 0))
        if cid and not self._find("clients", "client_id", cid):
            return self._fail(
                f"There is no client {cid} - it may be archived. "
                "Leave client_id out for internal work."
            )
        if not name.strip():
            return self._fail("A project needs a name - project_name.")
        if template and template not in self.project_templates:
            return self._fail(
                f"There is no project template {template} - it may be archived. "
                "See Admin > Templates > Projects."
            )
        row = self._insert(
            "projects",
            {
                "project_name": name[:255],
                "project_client_id": cid,
                **_pick(
                    b,
                    "project_description",
                    "project_start",
                    "project_due",
                    "project_budget_hours",
                    "project_manager",
                    "project_contact_id",
                ),
            },
        )
        raised = self.project_templates.get(template, 0) if template else 0
        for _ in range(raised):
            self._tickets_create(
                {
                    "ticket_subject": "Template ticket",
                    "client_id": cid,
                    "ticket_project_id": row["project_id"],
                }
            )
        if raised and row.get("project_contact_id") and self.sms_enabled:
            self.customer_events.extend(
                {
                    "kind": "sms",
                    "source": "project_create_template",
                    "project_id": row["project_id"],
                }
                for _ in range(raised)
            )
        r = self._created(row["project_id"])
        r.update(project_reference=f"PRJ-{row['project_id']}", tickets_raised=raised)
        return r, 200

    def _projects_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = f"PRJ-{row['project_id']}"
        if row.get("project_archived_at"):
            return self._fail(f"Project {ref} is archived - unarchive it to change it.")
        fields = _pick(
            b,
            "project_name",
            "project_description",
            "project_start",
            "project_due",
            "project_budget_hours",
            "project_manager",
            "project_contact_id",
        )
        if not fields:
            return self._fail(
                "Send at least one of project_name, project_description, "
                "project_start, project_due, "
                "project_budget_hours, project_manager or project_contact_id."
            )
        row.update(fields)
        return self._updated(), 200

    def _projects_apply_template(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = f"PRJ-{row['project_id']}"
        if row.get("project_archived_at") or row.get("project_completed_at"):
            state = (
                "it is archived."
                if row.get("project_archived_at")
                else "it is completed, reopen it first."
            )
            return self._fail(f"Project {ref} isn't open - {state}")
        template = _intval(b.get("project_template_id", 0))
        if not template or template not in self.project_templates:
            return self._fail(
                "project_template_id is one of your project templates - "
                "see Admin > Templates > Projects."
            )
        count = max(0, self.project_templates[template])
        for _ in range(count):
            self._tickets_create(
                {
                    "ticket_subject": "Template ticket",
                    "client_id": row.get("project_client_id", 0),
                    "ticket_project_id": row["project_id"],
                    "ticket_contact_id": row.get("project_contact_id", 0),
                }
            )
        if count and row.get("project_contact_id") and self.sms_enabled:
            self.customer_events.extend(
                {"kind": "sms", "source": "apply_template", "project_id": row["project_id"]}
                for _ in range(count)
            )
        return {"success": "True", "count": 1, "tickets_raised": count}, 200

    def _tickets_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tickets/create.php:115-148 stores ticket_client_id and generates ticket_url_key;
        # lines 189-190 add ticket_reference and ticket_url at the response top level.
        subject = str(b.get("ticket_subject", ""))
        cid = _intval(b.get("client_id", 0))
        project = _intval(b.get("ticket_project_id", 0))
        ticket_template = _intval(b.get("ticket_template_id", 0))
        if ticket_template and ticket_template not in self.ticket_templates:
            return self._fail(
                f"There is no ticket template {ticket_template} - it may have been archived. "
                "See Admin > Templates > Tickets.",
                400,
            )
        if not subject.strip() or (cid and not self._find("clients", "client_id", cid)):
            return self._fail(
                "Auth success but insert query failed, ensure ALL required variables are "
                "provided (and aren't duplicates where applicable) and database schema is "
                "up-to-date. Turn on error logging and look for 'undefined index'."
            )
        if project and not self._find("projects", "project_id", project):
            return self._fail(
                f"ticket_project_id {project} isn't one of the client's projects "
                "or an internal one.",
                400,
            )
        project_row = self._find("projects", "project_id", project) if project else None
        if project_row and _intval(project_row.get("project_client_id", 0)) not in (0, cid):
            return self._fail(
                f"ticket_project_id {project} isn't one of the client's projects "
                "or an internal one.",
                400,
            )
        status = _intval(b.get("ticket_status", 0))
        if status and (status in (4, 5) or status not in self.active_statuses):
            return self._fail(
                f"ticket_status {status} isn't a status a new ticket can have - an active one "
                "other than Resolved and Closed. See Admin > Settings > Tickets > Statuses.",
                400,
            )
        priority = b.get("ticket_priority", "Medium")
        priority = priority if priority in ("Low", "Medium", "High", "Urgent") else "Medium"
        n = self.ids["tickets"] + 1
        contact_id = _intval(b.get("ticket_contact_id", 0))
        if not contact_id and cid:
            primary = next(
                (
                    c
                    for c in self.rows["contacts"]
                    if _intval(c.get("contact_client_id")) == cid
                    and _intval(c.get("contact_primary", 0)) == 1
                ),
                None,
            )
            contact_id = _intval((primary or {}).get("contact_id", 0))
        row = self._insert(
            "tickets",
            {
                "ticket_subject": subject[:500],
                "ticket_details": str(b.get("ticket_details", "< blank >")) + "<br>",
                "ticket_priority": priority,
                "ticket_client_id": cid,
                "ticket_project_id": project,
                "ticket_contact_id": contact_id,
                "ticket_status": status or (2 if _intval(b.get("ticket_assigned_to", 0)) else 1),
                "ticket_url_key": f"fixture-url-{n}",
                "ticket_url": f"https://fake.invalid/ticket/{n}",
                "ticket_resolved_at": None,
                "ticket_closed_at": None,
                "ticket_assigned_to": _intval(b.get("ticket_assigned_to", 0)),
                "ticket_billable": _intval(b.get("ticket_billable", 0)) if cid else 0,
            },
        )
        # tickets/create.php notification needs ticket_notify/contact;
        # template SMS needs project contact.
        if (
            _intval(b.get("ticket_notify", 0))
            and row["ticket_contact_id"]
            and self.client_notifications_enabled
        ):
            self.customer_events.append(
                {"kind": "email", "source": "ticket_notify", "ticket_id": row["ticket_id"]}
            )
        # tickets/create.php template completion does not notify the client; project
        # template SMS is emitted by projects/create.php or apply_template.php above.
        r = self._created(row["ticket_id"])
        r.update(ticket_reference=f"TKT-{row['ticket_id']}", ticket_url=row["ticket_url"])
        return r, 200

    def _tickets_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tickets/update.php:16-29 requires exact client_id and returns zero affected rows;
        # tickets/ticket_model.php appends <br> and silently retains invalid priority.
        row = self._scoped("tickets", "ticket_id", b, exact=True)
        if not row or row.get("ticket_closed_at"):
            return self._fail(UPDATE_FAILURE)
        fields = _pick(
            b,
            "ticket_subject",
            "ticket_details",
            "ticket_priority",
            "ticket_assigned_to",
            "ticket_project_id",
        )
        # ticket_model.php appends <br>; invalid priority is silently ignored on update.
        if "ticket_details" in fields:
            fields["ticket_details"] = str(fields["ticket_details"]) + "<br>"
        if "ticket_subject" in fields:
            fields["ticket_subject"] = str(fields["ticket_subject"])[:500]
        if "ticket_priority" in fields and fields["ticket_priority"] not in (
            "Low",
            "Medium",
            "High",
            "Urgent",
        ):
            fields["ticket_priority"] = row.get("ticket_priority", "Low")
        if "ticket_assigned_to" in fields:
            fields["ticket_assigned_to"] = _intval(fields["ticket_assigned_to"])
        if "ticket_project_id" in fields:
            project_id = _intval(fields["ticket_project_id"])
            project = self._find("projects", "project_id", project_id) if project_id else None
            if project_id and (
                project is None
                or _intval(project.get("project_client_id", 0))
                not in (0, _intval(row.get("ticket_client_id", 0)))
            ):
                return self._fail(
                    f"ticket_project_id {project_id} isn't one of the client's projects "
                    "or an internal one.",
                    400,
                )
            fields["ticket_project_id"] = project_id
        fields = {k: v for k, v in fields.items() if row.get(k) != v}
        if not fields:
            return self._fail("No rows changed")
        row.update(fields)
        return self._updated(), 200

    def _tickets_resolve(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tickets/resolve.php:18,36 resolves without checking open tasks and sets status 4.
        row = self._scoped("tickets", "ticket_id", b, exact=True)
        if not row or row.get("ticket_resolved_at"):
            return self._fail(UPDATE_FAILURE)
        row.update(ticket_status=4, ticket_resolved_at="2026-01-02 12:00:00")
        if row.get("ticket_contact_id") and self.sms_enabled:
            self.customer_events.append(
                {"kind": "sms", "source": "resolve", "ticket_id": row["ticket_id"]}
            )
        return self._updated(), 200

    def _tasks_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tasks/create.php:24-43 rejects locked tickets and stores task_ticket_id.
        ticket = self._ticket_for_child(b)
        if not ticket:
            return self._fail(CREATE_FAILURE)
        if ticket.get("ticket_closed_at") or ticket.get("ticket_resolved_at"):
            state = (
                "closed."
                if ticket.get("ticket_closed_at")
                else "resolved - reopen it to add tasks."
            )
            return self._fail(f"Ticket {self._ticket_ref(ticket)} is {state}", 400)
        name = str(b.get("task_name", ""))
        if not name.strip():
            return self._fail("A task needs a name - task_name.", 400)
        row = self._insert(
            "tasks",
            {
                "task_name": name.strip()[:255],
                "task_ticket_id": ticket["ticket_id"],
                "task_completion_estimate": max(0, _intval(b.get("task_completion_estimate", 0))),
                "task_completed_at": None,
            },
        )
        return self._created(row["task_id"]), 200

    def _tasks_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("tasks", "task_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ticket = self._find("tickets", "ticket_id", _intval(row.get("task_ticket_id")))
        if not ticket:
            return self._fail(UPDATE_FAILURE)
        locked = self._task_lock_message(ticket)
        if locked:
            return self._fail(locked, 400)
        fields = _pick(b, "task_name", "task_order", "task_completion_estimate")
        if not fields:
            return self._fail(
                "Send at least one of task_name, task_order or task_completion_estimate.", 400
            )
        if "task_name" in fields and not str(fields["task_name"]).strip():
            return self._fail("A task needs a name - task_name.", 400)
        for key in ("task_order", "task_completion_estimate"):
            if key in fields:
                fields[key] = max(0, _intval(fields[key]))
        if "task_name" in fields:
            fields["task_name"] = str(fields["task_name"]).strip()[:255]
        row.update(fields)
        return self._updated(), 200

    def _tasks_complete(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tasks/complete.php:27-60 defaults completed=true, checks gates and inserts the note.
        row = self._scoped("tasks", "task_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ticket = self._find("tickets", "ticket_id", _intval(row.get("task_ticket_id")))
        if not ticket:
            return self._fail(UPDATE_FAILURE)
        locked = self._task_lock_message(ticket)
        if locked:
            return self._fail(locked, 400)
        complete = "completed" not in b or not _php_empty(b.get("completed"))
        name = str(row.get("task_name", ""))
        if complete and row.get("task_completed_at"):
            return self._fail(f"Task {name} is done already.", 400)
        if not complete and not row.get("task_completed_at"):
            return self._fail(f"Task {name} isn't done.", 400)
        gates = [
            a
            for a in self.rows["task_approvals"]
            if _intval(a.get("approval_task_id")) == row["task_id"]
            and a.get("approval_status") in ("pending", "declined")
        ]
        if complete and gates:
            declined = any(a.get("approval_status") == "declined" for a in gates)
            return self._fail(
                f"Task {name} can't be done - its approval was declined."
                if declined
                else f"Task {name} is waiting for approval.",
                400,
            )
        row.update(
            task_completed_at="2026-01-02 12:00:00" if complete else None,
            task_completed_by=1 if complete else None,
        )
        # tasks/complete.php:60 emits this exact internal reply and zero time.
        self._insert(
            "ticket_replies",
            {
                "ticket_reply": ("Completed Task" if complete else "Undo Completed Task")
                + f" - {name}",
                "ticket_reply_time_worked": "00:00:00",
                "ticket_reply_type": "Internal",
                "ticket_reply_ticket_id": ticket["ticket_id"] if ticket else 0,
            },
        )
        return self._updated(), 200

    def _approvals_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # task_approvals/create.php:34-64 validates and inserts approval_task_id/status pending.
        task = self._scoped("tasks", "task_id", b, exact=False)
        if not task:
            return self._fail(CREATE_FAILURE)
        ticket = self._find("tickets", "ticket_id", _intval(task.get("task_ticket_id")))
        if not ticket:
            return self._fail("Task not found.")
        name = str(task.get("task_name", ""))
        locked = self._task_lock_message(ticket)
        if locked:
            return self._fail(locked, 400)
        if task.get("task_completed_at"):
            return self._fail(f"Task {name} is done already.", 400)
        scope = str(b.get("approval_scope", ""))
        typ = str(b.get("approval_type", "any"))
        allowed = {"client": ("any", "technical", "billing"), "internal": ("any", "specific")}
        if scope not in allowed:
            return self._fail("approval_scope is who approves it - client or internal.", 400)
        if typ not in allowed[scope]:
            return self._fail(
                f"approval_type for {scope} is one of: {', '.join(allowed[scope])}.", 400
            )
        user = _intval(b.get("approval_required_user_id", 0))
        if typ == "specific" and user not in self.active_users:
            return self._fail(
                "approval_required_user_id is the agent who has to approve it - an active one, "
                "see technicians/read.php.",
                400,
            )
        cid = _intval(task.get("ticket_client_id", (ticket or {}).get("ticket_client_id", 0)))
        if scope == "client" and not cid:
            return self._fail(
                "An internal ticket has no client to approve it - use approval_scope internal.", 400
            )
        row = self._insert(
            "task_approvals",
            {
                "approval_task_id": task["task_id"],
                "approval_scope": scope,
                "approval_type": typ,
                "approval_required_user_id": user or None,
                "approval_status": "pending",
                "approval_created_by": 1,
            },
        )
        emailed = 1 if scope == "internal" and typ == "specific" and user != 1 else 0
        if (
            scope == "client"
            and ticket
            and ticket.get("ticket_contact_id")
            and self.client_notifications_enabled
        ):
            self.customer_events.append(
                {"kind": "email", "source": "client_approval", "approval_id": row["approval_id"]}
            )
            emailed = 1
        return {
            "success": "True",
            "count": "1",
            "data": [{"insert_id": row["approval_id"]}],
            "emailed": emailed,
        }, 200

    def _replies_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # ticket_replies/create.php:57-95 resolves ticket scope then inserts ticket_reply_ticket_id;
        # ticket_replies/ticket_reply_model.php normalizes reply type and duration.
        ticket = self._ticket_for_child(b, exact_client=True)
        if not ticket:
            return self._fail(CREATE_FAILURE)
        if ticket.get("ticket_closed_at") or _intval(ticket.get("ticket_status")) == 5:
            return self._fail("That ticket is closed - it takes no replies.", 400)
        typ = str(b.get("ticket_reply_type", "Internal")).lower().capitalize()
        if typ not in ("Internal", "Public"):
            typ = "Internal"
        status = _intval(b.get("ticket_status", 0))
        if status and (status not in self.active_statuses or status in (1, 5)):
            return self._fail(
                "ticket_status must be the id of an active status a reply may set - "
                "not New or Closed.",
                400,
            )
        if (
            status == 4
            and _intval(ticket.get("ticket_status")) != 4
            and any(
                _intval(t.get("task_ticket_id")) == ticket["ticket_id"]
                and not t.get("task_completed_at")
                for t in self.rows["tasks"]
            )
        ):
            return self._fail("The ticket's tasks aren't all done - it can't be resolved yet.", 400)
        text = str(b.get("ticket_reply", ""))
        if not text:
            return self._fail("A reply needs ticket_reply.")
        duration = str(b.get("ticket_reply_time_worked", "00:00:00"))
        if not re.fullmatch(r"\d{1,3}:[0-5]\d:[0-5]\d", duration):
            duration = "00:00:00"
        row = self._insert(
            "ticket_replies",
            {
                "ticket_reply": text,
                "ticket_reply_type": typ,
                "ticket_reply_time_worked": duration,
                "ticket_reply_ticket_id": ticket["ticket_id"],
                "ticket_reply_emailed": 0,
            },
        )
        contact = bool(ticket.get("ticket_contact_id"))
        if typ == "Public" and contact and self.client_notifications_enabled:
            self.customer_events.append(
                {"kind": "email", "source": "public_reply", "reply_id": row["ticket_reply_id"]}
            )
        if status:
            old = _intval(ticket.get("ticket_status", 0))
            ticket["ticket_status"] = status
            if status == 4 and old != 4:
                ticket["ticket_resolved_at"] = "2026-01-02 12:00:00"
            if status == 4 and old != 4 and contact and self.sms_enabled:
                self.customer_events.append(
                    {"kind": "sms", "source": "reply_status_4", "ticket_id": ticket["ticket_id"]}
                )
            if (
                status != old
                and status != 4
                and contact
                and self.client_notifications_enabled
                and self.first_response_status_mode == 2
            ):
                self.customer_events.append(
                    {
                        "kind": "email",
                        "source": "first_response_status",
                        "ticket_id": ticket["ticket_id"],
                    }
                )
        return self._created(row["ticket_reply_id"]), 200

    def _documents_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # documents/create.php:20 inserts document_client_id; client documents show in portal.
        name = str(b.get("document_name", ""))
        content = str(b.get("document_markdown", b.get("document_content", "")))
        if not name.strip() or not content.strip():
            return self._fail("Document name and content are required.")
        cid = _intval(b.get("client_id", 0))
        row = self._insert(
            "documents",
            {
                "document_name": name[:200],
                "document_description": str(b.get("document_description", "")),
                "document_client_id": cid,
                "document_client_visible": bool(cid),
                "document_content": content,
                "document_markdown": b.get("document_markdown"),
                "document_archived_at": None,
            },
        )
        if cid:
            self.customer_events.append(
                {"kind": "client_visible_document", "document_id": row["document_id"]}
            )
        return self._created(row["document_id"]), 200

    def _documents_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("documents", "document_id", b, exact=True)
        if not row:
            return self._fail(UPDATE_FAILURE)
        fields = _pick(
            b, "document_name", "document_description", "document_content", "document_markdown"
        )
        if not fields:
            return self._fail("Send at least one document field.")
        # documents/update.php:50-60 copies original scalar columns to each version.
        old = {k: deepcopy(v) for k, v in row.items() if k != "document_versions"}
        row.setdefault("document_versions", []).append(old)
        row.update(fields)
        return self._updated(), 200

    def _ticket_for_child(
        self, b: dict[str, Any], *, exact_client: bool = False
    ) -> dict[str, Any] | None:
        ticket = self._find("tickets", "ticket_id", _intval(b.get("ticket_id", 0)))
        if not ticket:
            return None
        cid = _intval(b.get("client_id", 0))
        actual = _intval(ticket.get("ticket_client_id", 0))
        if exact_client and cid and cid != actual:
            return None
        if cid and cid != actual:
            return None
        return ticket

    def _scoped(
        self, table: str, key: str, b: dict[str, Any], *, exact: bool
    ) -> dict[str, Any] | None:
        row = self._find(table, key, _intval(b.get(key, 0)))
        if not row:
            return None
        supplied = _intval(b.get("client_id", 0))
        if table == "tasks":
            parent = self._find("tickets", "ticket_id", _intval(row.get("task_ticket_id")))
            actual = _intval((parent or {}).get("ticket_client_id", 0))
        else:
            actual = _intval(row.get(SCOPE[table], 0))
        return None if (exact or supplied) and supplied != actual else row

    def _insert(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        return self.seed(table, **values)

    def _find(self, table: str, key: str, value: int) -> dict[str, Any] | None:
        return next((r for r in self.rows[table] if _intval(r.get(key, -1)) == value), None)

    @staticmethod
    def _fail(message: str, status: int = 200) -> tuple[dict[str, Any], int]:
        return {"success": "False", "message": message}, status

    @staticmethod
    def _created(iid: int) -> dict[str, Any]:
        return {"success": "True", "count": "1", "data": [{"insert_id": iid}]}

    @staticmethod
    def _updated() -> dict[str, Any]:
        return {"success": "True", "count": 1}

    @staticmethod
    def _ticket_ref(row: dict[str, Any]) -> str:
        return str(row.get("ticket_reference") or f"TKT-{row.get('ticket_id')}")

    @classmethod
    def _task_lock_message(cls, ticket: dict[str, Any] | None) -> str:
        if ticket and ticket.get("ticket_closed_at"):
            return f"Ticket {cls._ticket_ref(ticket)} is closed."
        if ticket and ticket.get("ticket_resolved_at"):
            return f"Ticket {cls._ticket_ref(ticket)} is resolved - reopen it to change its tasks."
        return ""


def _pick(source: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: source[k] for k in keys if k in source}


def _intval(value: Any) -> int:
    match = re.match(r"^[\s]*([+-]?\d+)", str(value if value is not None else ""))
    return int(match.group(1)) if match else 0


def _php_empty(value: Any) -> bool:
    return (
        value is None or value is False or value == 0 or value == "" or value == "0" or value == []
    )
