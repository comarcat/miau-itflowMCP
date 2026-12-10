"""Stateful, deterministic ITFlow 26.12.9 fake for ASGITransport tests."""

from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint


class Fault(Exception):
    """Injected transport fault."""


# Behaviour citations: api/v1/projects/create.php:14,37-38; tickets/update.php:13,16;
# tickets/resolve.php:18; tasks/complete.php:15,27; documents/update.php:39-45;
# documents/create.php:20; tickets/read.php and tickets/create.php. See ITFlow reference tree.
class FakeITFlow:
    """In-memory subset of ITFlow's closed MCP endpoint list."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.requests: list[dict[str, Any]] = []
        self.customer_events: list[dict[str, Any]] = []
        self.faults: dict[str, deque[str]] = defaultdict(deque)
        self._ids: dict[str, int] = defaultdict(int)
        self.app = Starlette(
            routes=[Route("/api/v1/{path:path}", self.handle, methods=["GET", "POST"])]
        )

    def seed(self, table: str, **row: Any) -> dict[str, Any]:
        """Seed a record with invented values; returns the stored record."""
        self._ids[table] = max(self._ids[table], int(row.get(_id_field(table), 0)))
        if not row.get(_id_field(table)):
            self._ids[table] += 1
            row[_id_field(table)] = self._ids[table]
        self.rows[table].append(deepcopy(row))
        return self.rows[table][-1]

    def seed_project(self, **values: Any) -> dict[str, Any]:
        return self.seed(
            "projects", **{"project_name": "Fixture Project", "project_client_id": 0, **values}
        )

    def seed_ticket(self, **values: Any) -> dict[str, Any]:
        return self.seed(
            "tickets", **{"ticket_subject": "Fixture ticket", "ticket_client_id": 0, **values}
        )

    def seed_task(self, **values: Any) -> dict[str, Any]:
        return self.seed("tasks", **{"task_name": "Fixture task", **values})

    def inject_fault(self, endpoint: str | ReadEndpoint | WriteEndpoint, *faults: str) -> None:
        """Queue timeout_before, timeout_after, 429, 5xx, invalid_json, cloudflare, 404."""
        self.faults[str(endpoint)].extend(faults)

    def human_approve(self, approval_id: int, *, declined: bool = False) -> None:
        row = self._find("task_approvals", "approval_id", approval_id)
        if row:
            row["approval_status"] = "declined" if declined else "approved"

    def human_change_ticket(self, ticket_id: int, **changes: Any) -> None:
        row = self._find("tickets", "ticket_id", ticket_id)
        if row:
            row.update(changes)

    def human_close_ticket(self, ticket_id: int) -> None:
        self.human_change_ticket(ticket_id, ticket_closed_at="2026-01-01 00:00:00")

    async def handle(self, request: Request) -> Response:
        path = request.path_params["path"]
        method = request.method
        params = dict(request.query_params)
        body: dict[str, Any] = {}
        if method == "POST":
            try:
                body = await request.json()
            except Exception:
                body = {}
        self.requests.append(
            {"method": method, "path": path, "params": params, "body": deepcopy(body)}
        )
        fault = self.faults[path].popleft() if self.faults[path] else None
        if fault == "timeout_before":
            raise TimeoutError
        if fault == "429":
            return JSONResponse({"success": "False"}, status_code=429)
        if fault == "5xx":
            return JSONResponse({"success": "False"}, status_code=503)
        if fault == "invalid_json":
            return Response("{", media_type="application/json")
        if fault == "cloudflare":
            return HTMLResponse("<html>Cloudflare</html>", status_code=502)
        if fault == "404":
            return JSONResponse({"success": "False"}, status_code=404)
        if method == "GET":
            endpoint = ReadEndpoint(path)
            data = self._read(endpoint, params)
            return JSONResponse(
                {"success": "True" if data else "False", "count": len(data), "data": data}
            )
        endpoint = WriteEndpoint(path)
        result = self._write(endpoint, body)
        if fault == "timeout_after":
            raise TimeoutError
        return JSONResponse(result)

    def _read(self, endpoint: ReadEndpoint, params: dict[str, str]) -> list[dict[str, Any]]:
        table = {
            ReadEndpoint.CLIENTS: "clients",
            ReadEndpoint.PROJECTS: "projects",
            ReadEndpoint.TICKETS: "tickets",
            ReadEndpoint.TASKS: "tasks",
            ReadEndpoint.TICKET_REPLIES: "ticket_replies",
            ReadEndpoint.DOCUMENTS: "documents",
        }[endpoint]
        id_key = _read_id(table)
        rows = self.rows[table]
        if params.get(id_key):
            rows = [r for r in rows if str(r.get(id_key)) == params[id_key]]
        if table == "tasks":
            rows = [
                r
                for r in rows
                if not params.get("ticket_id")
                or str(r.get("task_ticket_id")) == params["ticket_id"]
                or str(r.get("task_id")) == params["ticket_id"]
            ]
            for r in rows:
                r.setdefault(
                    "approvals",
                    [
                        deepcopy(a)
                        for a in self.rows["task_approvals"]
                        if a.get("approval_task_id") == r.get("task_id")
                    ],
                )
        if table == "projects" and params.get("project_id"):
            for r in rows:
                r["tickets"] = [
                    deepcopy(t)
                    for t in self.rows["tickets"]
                    if t.get("ticket_project_id") == r.get("project_id")
                ]
                r["stats"] = {
                    "tickets": len(r["tickets"]),
                    "open": sum(not t.get("ticket_resolved_at") for t in r["tickets"]),
                    "done": 0,
                    "overdue": 0,
                    "tasks": 0,
                    "tasks_done": 0,
                    "seconds": 0,
                    "billable_seconds": 0,
                    "unbilled_seconds": 0,
                }
        if params.get("client_id") is not None:
            rows = [
                r
                for r in rows
                if str(r.get(_client_field(table), r.get("ticket_client_id", 0)))
                == params["client_id"]
            ]
        return deepcopy(rows)

    def _write(self, endpoint: WriteEndpoint, body: dict[str, Any]) -> dict[str, Any]:
        table = endpoint.value.split("/")[0]
        action = endpoint.value.split("/")[1].split(".")[0]
        key = _id_field(table)
        if action == "create":
            row = deepcopy(body)
            # ITFlow ticket create maps unrecognized priority to Medium; reply time
            # parsing falls back to 00:00:00 (tickets/create.php:74;
            # ticket_replies/create.php:18,95).
            if table == "tickets" and row.get("ticket_priority") not in (
                None,
                "Low",
                "Medium",
                "High",
                "Urgent",
            ):
                row["ticket_priority"] = "Medium"
            if table == "ticket_replies":
                duration = str(row.get("ticket_reply_time_worked", "00:00:00"))
                if not __import__("re").fullmatch(r"\d{2}:\d{2}:\d{2}", duration):
                    row["ticket_reply_time_worked"] = "00:00:00"
            self._ids[table] += 1
            row[key] = self._ids[table]
            defaults = {
                "projects": {"project_client_id": 0},
                "tickets": {
                    "ticket_client_id": 0,
                    "ticket_url_key": "fake-key",
                    "ticket_url": "https://fake.invalid/access",
                },
                "tasks": {},
                "task_approvals": {},
                "ticket_replies": {"ticket_reply_type": "Internal"},
                "documents": {
                    "document_client_id": 0,
                    "document_client_visible": int(body.get("document_client_id", 0)) != 0,
                },
            }
            for k, v in defaults.get(table, {}).items():
                row.setdefault(k, v)
            self.rows[table].append(row)
            if table == "task_approvals" and body.get("approval_scope") == "client":
                self.customer_events.append({"kind": "email", "id": row[key]})
            if table == "documents" and int(row.get("document_client_id", 0)) != 0:
                self.customer_events.append({"kind": "client_visible_document", "id": row[key]})
            return {
                "success": "True",
                "count": "1",
                "data": [
                    {
                        "insert_id": row[key],
                        **(
                            {
                                "ticket_url_key": row["ticket_url_key"],
                                "ticket_url": row["ticket_url"],
                            }
                            if table == "tickets"
                            else {}
                        ),
                    }
                ],
            }
        if action == "apply_template":
            self.customer_events.append({"kind": "sms", "project_id": body.get("project_id")})
            return {"success": "True", "count": 1}
        target = body.get(key)
        row = self._find(table, key, int(target)) if target is not None else None
        if row is None:
            return {"success": "False", "message": "Not found"}
        if action in ("update", "complete", "resolve"):
            if table == "documents" and action == "update":
                row.setdefault("document_versions", []).append(deepcopy(row))
            if table == "tickets" and action == "update" and row.get("ticket_closed_at"):
                return {"success": "False", "message": "Closed"}
            if table == "tasks" and action == "complete":
                approvals = [
                    a
                    for a in self.rows["task_approvals"]
                    if a.get("approval_task_id") == row.get("task_id")
                ]
                if any(a.get("approval_status") in ("pending", "declined") for a in approvals):
                    return {"success": "False", "message": "Approvals pending"}
                row["task_completed_at"] = "2026-01-01 00:00:00"
                self.rows["ticket_replies"].append(
                    {
                        "ticket_reply_id": self._next("ticket_replies"),
                        "ticket_reply_ticket_id": row.get("task_ticket_id"),
                        "ticket_client_id": row.get("ticket_client_id", 0),
                        "ticket_reply_type": "Internal",
                        "ticket_reply": "Task completed automatically",
                    }
                )
            if table == "tickets" and action == "resolve":
                row["ticket_resolved_at"] = "2026-01-01 00:00:00"
            changed = any(row.get(k) != v for k, v in body.items() if k != key)
            if action == "update":
                row.update({k: v for k, v in body.items() if k != key})
            if table == "tickets" and action == "update" and not changed:
                return {"success": "False", "message": "No rows changed"}
            return {"success": "True", "count": 1}
        return {"success": "False", "message": "Unsupported"}

    def _next(self, table: str) -> int:
        self._ids[table] += 1
        return self._ids[table]

    def _find(self, table: str, key: str, value: int) -> dict[str, Any] | None:
        return next((r for r in self.rows[table] if int(r.get(key, -1)) == value), None)


def _id_field(table: str) -> str:
    return {
        "projects": "project_id",
        "tickets": "ticket_id",
        "tasks": "task_id",
        "task_approvals": "approval_id",
        "ticket_replies": "ticket_reply_id",
        "documents": "document_id",
        "clients": "client_id",
    }[table]


def _read_id(table: str) -> str:
    return _id_field(table)


def _client_field(table: str) -> str:
    return {
        "projects": "project_client_id",
        "tickets": "ticket_client_id",
        "tasks": "ticket_client_id",
        "ticket_replies": "ticket_client_id",
        "documents": "document_client_id",
        "clients": "client_id",
    }[table]
