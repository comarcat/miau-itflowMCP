"""Stateful fake for the ITFlow 26.12.9 MCP endpoint allowlist.

Known approximations: invoice, fill-ins and category; reply status
corner cases; 405/401 order; key in the body; truncation; flat 403. Behavior
comments cite the read-only ITFlow source tree.
"""

from __future__ import annotations

import asyncio
import re
import socket
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint

TABLES = {
    ReadEndpoint.CLIENTS: "clients",
    ReadEndpoint.PROJECTS: "projects",
    ReadEndpoint.TICKETS: "tickets",
    ReadEndpoint.TASKS: "tasks",
    ReadEndpoint.TICKET_REPLIES: "ticket_replies",
    ReadEndpoint.DOCUMENTS: "documents",
    ReadEndpoint.CREDENTIALS: "credentials",
    ReadEndpoint.CONTACTS: "contacts",
    ReadEndpoint.ASSETS: "assets",
    ReadEndpoint.SOFTWARE: "software",
    ReadEndpoint.KB_ARTICLES: "kb_articles",
    ReadEndpoint.CATEGORIES: "categories",
}
KEYS = {
    "clients": "client_id",
    "contacts": "contact_id",
    "users": "user_id",
    "projects": "project_id",
    "tickets": "ticket_id",
    "tasks": "task_id",
    "task_approvals": "approval_id",
    "project_phases": "project_phase_id",
    "ticket_replies": "ticket_reply_id",
    "documents": "document_id",
    "credentials": "credential_id",
    "ticket_ccs": "ticket_cc_id",
    "assets": "asset_id",
    "software": "software_id",
    "kb_articles": "kb_article_id",
    "categories": "category_id",
}
SCOPE = {
    "clients": "client_id",
    "projects": "project_client_id",
    "tickets": "ticket_client_id",
    "tasks": "ticket_client_id",
    "task_approvals": "ticket_client_id",
    "ticket_replies": "ticket_client_id",
    "documents": "document_client_id",
    "credentials": "credential_client_id",
    "contacts": "contact_client_id",
    "assets": "asset_client_id",
    "software": "software_client_id",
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
    "drop",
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
        clock: Any = None,
        loopback_mode: bool = False,
        api_key_client_ids: set[int] | None = None,
    ) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.requests: list[dict[str, Any]] = []
        self.customer_events: list[dict[str, Any]] = []
        self.api_key = api_key
        self.decrypt_password = "fake-decrypt-password"
        self.permission_mode = permission_mode
        self.sms_enabled = sms_enabled
        self.client_notifications_enabled = client_notifications_enabled
        self.first_response_status_mode = first_response_status_mode
        self.loopback_mode = loopback_mode
        self.api_key_client_ids = api_key_client_ids
        self._default_clock = clock is None
        self._clock_value = datetime(2026, 12, 10, tzinfo=UTC)
        self.clock = clock or (lambda: self._clock_value)
        self.today = self.clock().date().isoformat()
        self.ids: dict[str, int] = defaultdict(int)
        self.calls: dict[str, int] = defaultdict(int)
        self.faults: list[dict[str, Any]] = []
        self.ignored_kb_update_fields: set[str] = set()
        self.malformed_kb_tags = False
        self._kb_tag_ids: dict[str, int] = {}
        self.project_templates: dict[int, list[dict[str, Any]]] = {
            101: [
                {
                    "subject": "Template ticket",
                    "details": "Template details",
                    "priority": "Medium",
                    "agent": 1,
                    "tasks": [{"name": "Template task", "order": 1}],
                }
            ]
        }
        self.ticket_templates: set[int] = {201}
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
        now = self._now()
        if table == "tickets":
            row.setdefault("ticket_prefix", "TKT-")
            row.setdefault("ticket_number", iid)
            row.setdefault("ticket_url_key", f"fixture-url-{iid}")
            row.setdefault("ticket_resolved_at", None)
            row.setdefault("ticket_closed_at", None)
            row.setdefault("ticket_created_at", now)
            row.setdefault("ticket_updated_at", None)
        elif table == "ticket_ccs":
            row.setdefault("ticket_cc_name", "Fixture CC")
            row.setdefault("ticket_cc_email", "cc@example.invalid")
        elif table == "projects":
            row.setdefault("project_prefix", "PRJ-")
            row.setdefault("project_number", iid)
            row.setdefault("project_created_at", now)
            row.setdefault("project_updated_at", None)
        elif table in {"tasks", "documents", "ticket_replies"}:
            prefix = {"tasks": "task", "documents": "document", "ticket_replies": "ticket_reply"}[
                table
            ]
            row.setdefault(f"{prefix}_created_at", now)
            row.setdefault(f"{prefix}_updated_at", None)
        elif table == "credentials":
            row.setdefault("credential_created_at", now)
            row.setdefault("credential_updated_at", None)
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

    def seed_project_template(
        self,
        template_id: int,
        tickets: list[dict[str, Any]] | None = None,
        *,
        ticket_count: int | None = None,
    ) -> None:
        if tickets is None:
            tickets = [
                {
                    "subject": f"Template ticket {i + 1}",
                    "details": "Template details",
                    "priority": "Medium",
                    "agent": 1,
                    "tasks": [],
                }
                for i in range(ticket_count if ticket_count is not None else 1)
            ]
        self.project_templates[template_id] = deepcopy(tickets)

    def seed_client(
        self, client_id: int = 0, *, name: str = "Fictional Client", **values: Any
    ) -> dict[str, Any]:
        return self.seed("clients", client_id=client_id, client_name=name, **values)

    def seed_contact(
        self, client_id: int, contact_id: int = 0, *, name: str = "Fictional Contact", **values: Any
    ) -> dict[str, Any]:
        return self.seed(
            "contacts",
            contact_id=contact_id,
            contact_client_id=client_id,
            contact_name=name,
            **values,
        )

    def seed_agent(
        self, user_id: int = 0, *, name: str = "Fictional Agent", active: bool = True, **values: Any
    ) -> dict[str, Any]:
        row = self.seed(
            "users",
            user_id=user_id,
            user_name=name,
            user_type=1,
            user_status=1 if active else 0,
            **values,
        )
        if active:
            self.active_users.add(row["user_id"])
        else:
            self.active_users.discard(row["user_id"])
        return row

    def seed_reply(self, ticket_id: int, **values: Any) -> dict[str, Any]:
        return self.seed("ticket_replies", ticket_reply_ticket_id=ticket_id, **values)

    def seed_ticket_cc(self, ticket_id: int, **values: Any) -> dict[str, Any]:
        return self.seed("ticket_ccs", ticket_cc_ticket_id=ticket_id, **values)

    def seed_approval(self, task_id: int, **values: Any) -> dict[str, Any]:
        return self.seed(
            "task_approvals",
            **{"approval_task_id": task_id, "approval_status": "pending", **values},
        )

    def seed_document(self, **values: Any) -> dict[str, Any]:
        return self.seed("documents", **values)

    def seed_kb_article(self, **values: Any) -> dict[str, Any]:
        return self.seed("kb_articles", **values)

    def _kb_api_tags(self, tags: Any) -> list[Any]:
        if not isinstance(tags, list):
            return tags
        result: list[Any] = []
        for tag in tags:
            if isinstance(tag, dict):
                result.append(deepcopy(tag))
                continue
            if not isinstance(tag, str):
                result.append(deepcopy(tag))
                continue
            if tag.isascii() and tag.isdecimal():
                tag_id = int(tag)
                tag_name = tag
            else:
                tag_id = self._kb_tag_ids.setdefault(tag, len(self._kb_tag_ids) + 1)
                tag_name = tag
            result.append(
                {
                    "tag_id": tag_id,
                    "tag_name": tag_name,
                    "tag_description": None,
                    "tag_kind": "kb_article",
                    "tag_type": 13,
                    "tag_color": "#64748b",
                    "tag_icon": "",
                    "tag_archived_at": None,
                }
            )
        return result

    def seed_category(self, **values: Any) -> dict[str, Any]:
        return self.seed("categories", **values)

    def seed_asset(self, **values: Any) -> dict[str, Any]:
        return self.seed("assets", **values)

    def seed_software(self, **values: Any) -> dict[str, Any]:
        return self.seed("software", **values)

    @asynccontextmanager
    async def loopback(self) -> AsyncIterator[str]:
        """Run the ASGI app on localhost and always stop the temporary server."""

        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(self.app, log_level="critical", access_log=False))
        was_loopback = self.loopback_mode
        self.loopback_mode = True
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            for _ in range(500):
                if server.started:
                    break
                if task.done():
                    await task
                await asyncio.sleep(0.01)
            if not server.started:
                raise RuntimeError("Fake ITFlow loopback server did not start")
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            if not task.done():
                await task
            listener.close()
            self.loopback_mode = was_loopback

    def assert_no_customer_contact(self) -> None:
        """Fail if any email, SMS, client document, or public reply can reach a customer."""
        reached = [
            event
            for event in self.customer_events
            if event.get("kind") in {"email", "sms", "client_visible_document"}
        ]
        public_replies = [
            row for row in self.rows["ticket_replies"] if row.get("ticket_reply_type") == "Public"
        ]
        visible_documents = [
            row
            for row in self.rows["documents"]
            if row.get("document_client_visible") and _intval(row.get("document_client_id", 0))
        ]
        if reached or public_replies or visible_documents:
            raise AssertionError(
                "Customer contact occurred: "
                f"events={reached!r}, public_replies={public_replies!r}, "
                f"client_documents={visible_documents!r}"
            )

    def inject_fault(
        self,
        endpoint: str | ReadEndpoint | WriteEndpoint,
        fault: str,
        *,
        nth: int = 1,
        after: bool = False,
        times: int | None = 1,
        persistent: bool = False,
        retry_after: int = 30,
    ) -> None:
        path = str(endpoint)
        if path not in ENDPOINTS:
            raise ValueError(f"Unknown endpoint: {path}")
        if fault not in FAULTS:
            raise ValueError(f"Unknown fault: {fault}")
        if nth < 1:
            raise ValueError("nth must be positive")
        if retry_after < 0:
            raise ValueError("retry_after must not be negative")
        if times is not None and times < 1:
            raise ValueError("times must be positive or None")
        if persistent:
            times = None
        self.faults.append(
            {
                "path": path,
                "at": self.calls[path] + nth,
                "fault": fault,
                "after": after,
                "remaining": times,
                "retry_after": retry_after,
            }
        )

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
        row["ticket_updated_at"] = self._now()

    def human_close_ticket(self, ticket_id: Any) -> None:
        row = self._need("tickets", "ticket_id", ticket_id)
        row.update(
            ticket_status=5,
            ticket_resolved_at=row.get("ticket_resolved_at") or self._now(),
            ticket_closed_at=self._now(),
            ticket_closed_by=1,
            ticket_updated_at=self._now(),
        )
        self._insert(
            "ticket_replies",
            {
                "ticket_reply": "Ticket closed.",
                "ticket_reply_type": "Internal",
                "ticket_reply_time_worked": "00:00:00",
                "ticket_reply_by": 1,
                "ticket_reply_ticket_id": row["ticket_id"],
            },
        )

    def human_close_ticket_unresolved(self, ticket_id: Any) -> None:
        row = self._need("tickets", "ticket_id", ticket_id)
        row.update(
            ticket_status=5,
            ticket_closed_at=self._now(),
            ticket_closed_by=1,
            ticket_updated_at=self._now(),
        )

    def _now(self) -> str:
        return self.clock().strftime("%Y-%m-%d %H:%M:%S")

    def _advance_write_clock(self) -> None:
        if self._default_clock:
            self._clock_value += timedelta(seconds=1)

    async def handle(self, request: Request) -> Response:
        path = request.path_params["path"]
        headers = dict(request.headers)
        if "x-api-key" in headers:
            headers["x-api-key"] = "[REDACTED]"
        body = {}
        if request.method in {"GET", "POST"} and request.headers.get("content-type", "").startswith(
            "application/json"
        ):
            try:
                body = await request.json()
            except Exception:
                body = {}
        params = dict(request.query_params)
        logged_params = dict(params)
        if "api_key" in logged_params:
            logged_params["api_key"] = "[REDACTED]"
        entry = {
            "method": request.method,
            "path": path,
            "params": logged_params,
            "body": deepcopy(body) if isinstance(body, dict) else {},
            "headers": headers,
            "response_status": None,
            "fault": None,
        }
        self.requests.append(entry)
        try:
            response = await self._dispatch(request, path, body, params, entry)
        except Exception:
            entry["response_status"] = None
            raise
        entry["response_status"] = response.status_code
        return response

    async def _dispatch(
        self,
        request: Request,
        path: str,
        body: Any,
        params: dict[str, str],
        entry: dict[str, Any],
    ) -> Response:
        known = path in ENDPOINTS
        method = "GET" if path in {e.value for e in ReadEndpoint} else "POST"
        if not known:
            return JSONResponse({"success": "False", "message": "Not found"}, status_code=404)
        if request.method != method:
            return JSONResponse(
                {"success": "False", "message": "Method not allowed"}, status_code=405
            )
        if "api_key" in params or request.headers.get("x-api-key") != self.api_key:
            return JSONResponse({"success": "False", "message": "Unauthorized"}, status_code=401)
        if path in {
            WriteEndpoint.CREDENTIALS_CREATE.value,
            WriteEndpoint.CREDENTIALS_UPDATE.value,
            ReadEndpoint.CREDENTIALS.value,
        }:
            decrypt = body.get("api_key_decrypt_password") if isinstance(body, dict) else None
            if not decrypt:
                return Response(status_code=200)
            if decrypt != self.decrypt_password:
                return JSONResponse(
                    {
                        "success": "False",
                        "message": "api_key_decrypt_password is not the one set for this API key",
                    },
                    status_code=200,
                )
        if self.permission_mode:
            return JSONResponse({"success": "False", "message": "Forbidden"}, status_code=403)
        self.calls[path] += 1
        if method == "POST":
            self._advance_write_clock()
        rule = next(
            (f for f in self.faults if f["path"] == path and f["at"] <= self.calls[path]), None
        )
        fault = rule["fault"] if rule else None
        entry["fault"] = fault
        if rule and not rule["after"]:
            self._consume_fault(rule)
            if self.loopback_mode and fault in {"read_timeout", "drop"}:
                return self._fault_stream(fault)
            if fault == "read_timeout":
                raise httpx.ReadTimeout("fake read timeout", request=request)
            response = self._fault(fault, request, rule)
            if response:
                return response
        if method == "GET":
            endpoint = ReadEndpoint(path)
            if endpoint is ReadEndpoint.CREDENTIALS:
                if not body.get("api_key_decrypt_password"):
                    return JSONResponse({"success": "False", "message": ""}, status_code=200)
                if body.get("api_key_decrypt_password") != self.decrypt_password:
                    return JSONResponse(
                        {
                            "success": "False",
                            "message": (
                                "api_key_decrypt_password is not the one set for this API key"
                            ),
                        },
                        status_code=200,
                    )
                result, status = self._credential_read(params)
            else:
                result, status = self._read(endpoint, params)
        else:
            result, status = self._write(
                WriteEndpoint(path), body if isinstance(body, dict) else {}
            )
        if rule and rule["after"]:
            self._consume_fault(rule)
            if fault == "drop" and not self.loopback_mode:
                raise httpx.ReadError(
                    "fake connection dropped after applying the write", request=request
                )
            if self.loopback_mode and fault in {"read_timeout", "drop"}:
                return self._fault_stream(fault)
            response = self._fault(fault, request, rule)
            if response:
                return response
        if fault == "read_timeout":
            raise httpx.ReadTimeout("fake read timeout", request=request)
        if method == "GET":
            result = _stringify_read_rows(result)
        return JSONResponse(result, status_code=status)

    @staticmethod
    def _fault_stream(fault: str) -> StreamingResponse:
        async def broken_stream():
            if fault == "read_timeout":
                await asyncio.Event().wait()
            raise OSError("simulated upstream disconnect")
            yield b""

        return StreamingResponse(broken_stream())

    def _consume_fault(self, rule: dict[str, Any]) -> None:
        if rule["remaining"] is not None:
            rule["remaining"] -= 1
            if rule["remaining"] <= 0:
                self.faults.remove(rule)

    def _fault(
        self, fault: str, request: Request, rule: dict[str, Any] | None = None
    ) -> Response | None:
        if fault == "connect_timeout":
            raise httpx.ConnectTimeout("fake connect timeout", request=request)
        if fault == "drop":
            raise httpx.ConnectError("fake connection dropped", request=request)
        if fault == "read_timeout":
            return None
        if fault == "429":
            return JSONResponse(
                {"success": "False", "message": "Rate limited"},
                status_code=429,
                headers={"Retry-After": str((rule or {}).get("retry_after", 30))},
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
                rows = [r for r in rows if _intval(r.get("task_ticket_id")) == iid]
            # tasks/read.php:42-47 joins approvals at read time; never stores a snapshot in a task.
            rows = [
                {
                    **r,
                    "ticket_client_id": (
                        self._find("tickets", "ticket_id", _intval(r.get("task_ticket_id"))) or {}
                    ).get("ticket_client_id", 0),
                    "approvals": [
                        {
                            key: deepcopy(a[key])
                            for key in (
                                "approval_id",
                                "approval_scope",
                                "approval_type",
                                "approval_required_user_id",
                                "approval_status",
                                "approval_created_by",
                                "approval_approved_by",
                                "approval_task_id",
                            )
                            if key in a
                        }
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
        scoped_by_client = {
            "clients",
            "projects",
            "tickets",
            "documents",
            "contacts",
            "assets",
            "software",
        }
        if table in scoped_by_client and "client_id" in p:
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
                reply_type = str(p["type"]).lower().capitalize()
                if reply_type in {"Internal", "Public", "Client"}:
                    rows = [r for r in rows if r.get("ticket_reply_type") == reply_type]
            if not _intval(p.get("include_archived", 0)):
                rows = [r for r in rows if not r.get("ticket_reply_archived_at")]
            rows.sort(key=lambda row: _intval(row.get("ticket_reply_id")))
        if table == "kb_articles":
            # functions/kb.php:98 kbClientSql: given a client, ITFlow returns only its
            # published, client-visible or public articles, and never an agents-only one.
            if "kb_article_id" not in p and not _intval(p.get("archived", 0)):
                rows = [r for r in rows if not r.get("kb_article_archived_at")]
            if "client_id" in p:
                cid = _intval(p["client_id"])
                rows = [
                    r
                    for r in rows
                    if r.get("kb_article_published_at")
                    and (
                        r.get("kb_article_visibility") == "public"
                        or (
                            r.get("kb_article_visibility") == "clients"
                            and (
                                _intval(r.get("kb_article_all_clients", 0))
                                or cid in [_intval(c) for c in r.get("kb_article_client_ids", [])]
                            )
                        )
                    )
                ]
            if "category_id" in p:
                cat = _intval(p["category_id"])
                rows = [r for r in rows if _intval(r.get("kb_article_category_id", 0)) == cat]
            if "q" in p:
                needle = str(p["q"]).casefold()
                rows = [
                    r
                    for r in rows
                    if needle
                    in " ".join(
                        str(r.get(field) or "")
                        for field in (
                            "kb_article_title",
                            "kb_article_summary",
                            "kb_article_markdown",
                            "kb_article_content",
                        )
                    ).casefold()
                ]
            rows.sort(
                key=lambda row: (
                    str(row.get("kb_article_updated_at") or row.get("kb_article_created_at") or ""),
                    _intval(row.get("kb_article_id")),
                ),
                reverse=True,
            )
            rows = [
                {
                    **row,
                    "kb_article_summary": row.get("kb_article_summary") or None,
                    "kb_article_all_clients": bool(_intval(row.get("kb_article_all_clients", 0))),
                    "kb_article_client_ids": [
                        client_id
                        for client_id in row.get("kb_article_client_ids", [])
                        if self.api_key_client_ids is None
                        or _intval(client_id) in self.api_key_client_ids
                    ],
                    "kb_article_client_tag_ids": list(row.get("kb_article_client_tag_ids", [])),
                    # api/v1/kb_articles/read.php calls tagApiAttach(), whose `tags`
                    # array contains tagApiRow() objects rather than input strings.
                    "tags": [None]
                    if self.malformed_kb_tags
                    else self._kb_api_tags(row.get("tags", [])),
                }
                for row in rows
            ]
        if table == "categories":
            if not _intval(p.get("archived", 0)):
                rows = [r for r in rows if not r.get("category_archived_at")]
            if "kind" in p:
                kind = str(p["kind"]).casefold()
                rows = [r for r in rows if str(r.get("category_type", "")).casefold() == kind]
        if table in {"contacts", "assets", "software"} and not _intval(p.get("archived", 0)):
            archived = {
                "contacts": "contact_archived_at",
                "assets": "asset_archived_at",
                "software": "software_archived_at",
            }[table]
            rows = [r for r in rows if not r.get(archived)]
        if table == "documents":
            rows = [r for r in rows if not r.get("document_archived_at")]
            for row in rows:
                row.pop("document_versions", None)
        if table == "projects" and "project_id" in p and rows:
            rows = [self._project_detail(rows[0])]
        if table == "projects":
            for row in rows:
                row.setdefault("project_reference", self._project_ref(row))
        if table == "tickets":
            for row in rows:
                row["ticket_ccs"] = [
                    {
                        key: deepcopy(cc[key])
                        for key in ("ticket_cc_id", "ticket_cc_name", "ticket_cc_email")
                        if key in cc
                    }
                    for cc in self.rows["ticket_ccs"]
                    if _intval(cc.get("ticket_cc_ticket_id")) == _intval(row.get("ticket_id"))
                ]
                row.setdefault("ticket_url_key", f"fixture-url-{row.get('ticket_id')}")
                row.pop("ticket_url", None)
                if "ticket_id" not in p:
                    row.pop("ticket_status_name", None)
        if table == "tickets" and "ticket_id" in p:
            for row in rows:
                row["ticket_status_name"] = row.get("ticket_status_name") or self._status(
                    _intval(row.get("ticket_status"))
                )
        if table == "tasks":
            rows.sort(key=lambda r: (_intval(r.get("task_order", 0)), _intval(r.get("task_id", 0))))
        if table != "tasks":
            limit = max(1, _intval(p.get("limit", 50)))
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

    def _credential_read(self, p: dict[str, str]) -> tuple[dict[str, Any], int]:
        rows = deepcopy(self.rows["credentials"])
        if "credential_id" in p:
            rows = [
                r for r in rows if _intval(r.get("credential_id")) == _intval(p["credential_id"])
            ]
        if "client_id" in p:
            rows = [
                r for r in rows if _intval(r.get("credential_client_id")) == _intval(p["client_id"])
            ]
        rows = [r for r in rows if not r.get("credential_archived_at")]
        limit = max(1, _intval(p.get("limit", 50)))
        offset = max(0, _intval(p.get("offset", 0)))
        rows = rows[offset : offset + limit]
        if not rows:
            return {
                "success": "False",
                "message": (
                    "No resource (for this client and company) with the specified parameter(s)."
                ),
            }, 200
        return {"success": "True", "count": len(rows), "data": rows}, 200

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
        if e is WriteEndpoint.CREDENTIALS_CREATE:
            return self._credentials_create(b)
        if e is WriteEndpoint.CREDENTIALS_UPDATE:
            return self._credentials_update(b)
        unsupported = {
            WriteEndpoint.TICKETS_CREATE: {
                "ticket_asset_id",
                "ticket_vendor_id",
                "ticket_vendor_ticket_number",
                "ticket_vendor_ticket_id",
                "ticket_category",
                "ticket_ccs",
                "ticket_template_fill_ins",
                "ticket_invoice_id",
            },
            WriteEndpoint.TICKETS_UPDATE: {
                "ticket_asset_id",
                "ticket_vendor_id",
                "ticket_vendor_ticket_number",
                "ticket_vendor_ticket_id",
                "ticket_category",
                "ticket_invoice_id",
            },
            WriteEndpoint.DOCUMENTS_CREATE: {"document_folder_id"},
            WriteEndpoint.DOCUMENTS_UPDATE: {"document_folder_id"},
        }
        for field in unsupported.get(e, set()):
            if field in b:
                raise RuntimeError(f"{e.value} field {field} is not modelled")
        handlers = {
            WriteEndpoint.PROJECTS_CREATE: self._projects_create,
            WriteEndpoint.PROJECTS_UPDATE: self._projects_update,
            WriteEndpoint.PROJECTS_APPLY_TEMPLATE: self._projects_apply_template,
            WriteEndpoint.PROJECTS_ARCHIVE: self._projects_archive,
            WriteEndpoint.PROJECTS_UNARCHIVE: self._projects_unarchive,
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
            WriteEndpoint.KB_ARTICLES_CREATE: self._kb_articles_create,
            WriteEndpoint.KB_ARTICLES_UPDATE: self._kb_articles_update,
            WriteEndpoint.KB_ARTICLES_ARCHIVE: self._kb_articles_archive,
            WriteEndpoint.KB_ARTICLES_UNARCHIVE: self._kb_articles_unarchive,
        }
        return handlers[e](b)

    def _credentials_create(self, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        for field in ("credential_username", "credential_password", "credential_otp_secret"):
            value = body.get(field, "")
            if isinstance(value, str) and len(value.encode("utf-8")) > 350:
                return self._fail(
                    f"credential_{field.removeprefix('credential_')} is too long to store.", 400
                )
        if not body.get("credential_name"):
            return self._fail("credential_name is required.", 400)
        if not body.get("credential_password"):
            return self._fail("credential_password is required.", 400)
        row = {key: value for key, value in body.items() if key.startswith("credential_")}
        row.setdefault("credential_client_id", _intval(body.get("client_id", 0)))
        row.setdefault("credential_description", "")
        row.setdefault("credential_category", "")
        row.setdefault("credential_uri", "")
        row.setdefault("credential_uri_2", "")
        row.setdefault("credential_username", "")
        row.setdefault("credential_otp_secret", "")
        row.setdefault("credential_favorite", 0)
        row.setdefault("credential_folder_id", 0)
        row["credential_created_at"] = self._now()
        row["credential_updated_at"] = None
        inserted = self.seed("credentials", **row)
        return {
            "success": "True",
            "count": "1",
            "data": [{"insert_id": inserted["credential_id"]}],
        }, 200

    def _credentials_update(self, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._find("credentials", "credential_id", _intval(body.get("credential_id")))
        if row is None:
            return self._fail("No credential found.", 400)
        for field in ("credential_username", "credential_password", "credential_otp_secret"):
            value = body.get(field)
            if isinstance(value, str) and len(value.encode("utf-8")) > 350:
                return self._fail(
                    f"credential_{field.removeprefix('credential_')} is too long to store.", 400
                )
        row.update(
            {
                key: value
                for key, value in body.items()
                if key.startswith("credential_") and key != "credential_id"
            }
        )
        row["credential_updated_at"] = self._now()
        return {"success": "True", "count": 1}, 200

    def _projects_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # projects/create.php:33-70 validates the client/template and stores project_client_id;
        # lines 83-85 return project_reference and tickets_raised.
        name = _escape_sql(b.get("project_name", ""))
        cid = _intval(b.get("client_id", 0))
        template = _intval(b.get("project_template_id", 0))
        if cid and not self._find("clients", "client_id", cid):
            return self._fail(
                f"There is no client {cid} - it may be archived. "
                "Leave client_id out for internal work.",
                400,
            )
        if not name.strip():
            return self._fail("A project needs a name - project_name.", 400)
        if template and template not in self.project_templates:
            return self._fail(
                f"There is no project template {template} - it may be archived. "
                "See Admin > Templates > Projects.",
                400,
            )
        values, error = self._project_model(b, cid)
        if error:
            return self._fail(error, 400)
        row = self._insert(
            "projects",
            {
                **values,
                "project_client_id": cid,
            },
        )
        raised = (
            self._apply_project_template(
                row,
                template,
                _intval(b.get("assign_to_manager", 0)),
                source="project_create_template",
            )
            if template
            else 0
        )
        r = self._created(row["project_id"])
        r.update(project_reference=self._project_ref(row), tickets_raised=raised)
        return r, 200

    def _projects_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = self._project_ref(row)
        if row.get("project_archived_at"):
            return self._fail(f"Project {ref} is archived - unarchive it to change it.", 400)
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
                "project_budget_hours, project_manager or project_contact_id.",
                400,
            )
        values, error = self._project_model(fields, _intval(row.get("project_client_id", 0)), row)
        if error:
            return self._fail(error, 400)
        row.update(values)
        row["project_updated_at"] = self._now()
        return self._updated(), 200

    def _projects_archive(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """projects/archive.php: sets project_archived_at on an open project."""
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = self._project_ref(row)
        if row.get("project_archived_at"):
            return self._fail(f"Project {ref} is already archived.", 400)
        row["project_archived_at"] = self._now()
        row["project_updated_at"] = self._now()
        return self._updated(), 200

    def _projects_unarchive(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """projects/unarchive.php: clears project_archived_at."""
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = self._project_ref(row)
        if not row.get("project_archived_at"):
            return self._fail(f"Project {ref} is not archived.", 400)
        row["project_archived_at"] = None
        row["project_updated_at"] = self._now()
        return self._updated(), 200

    def _projects_apply_template(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._scoped("projects", "project_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ref = self._project_ref(row)
        if row.get("project_archived_at") or row.get("project_completed_at"):
            state = (
                "it is archived."
                if row.get("project_archived_at")
                else "it is completed, reopen it first."
            )
            return self._fail(f"Project {ref} isn't open - {state}", 400)
        template = _intval(b.get("project_template_id", 0))
        if not template or template not in self.project_templates:
            return self._fail(
                "project_template_id is one of your project templates - "
                "see Admin > Templates > Projects.",
                400,
            )
        count = self._apply_project_template(
            row, template, _intval(b.get("assign_to_manager", 0)), source="apply_template"
        )
        return {"success": "True", "count": 1, "tickets_raised": count}, 200

    def _project_model(
        self, body: dict[str, Any], client_id: int, current: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], str]:
        """projects/project_model.php:18-79 validates only sent fields."""
        values: dict[str, Any] = {}
        if "project_name" in body:
            value = _escape_sql(body["project_name"])
            if not value:
                return {}, "A project needs a name - project_name."
            values["project_name"] = value[:255]
        for field in ("project_description",):
            if field in body:
                values[field] = _escape_sql(body[field])
        for field in ("project_start", "project_due"):
            if field in body:
                value = _escape_sql(body[field])
                if value:
                    try:
                        datetime.strptime(value, "%Y-%m-%d")
                    except ValueError:
                        return {}, f"{field} is a date - 2026-11-05 - or empty for none."
                values[field] = value or None
        start = values.get("project_start", (current or {}).get("project_start"))
        due = values.get("project_due", (current or {}).get("project_due"))
        if start and due and due < start:
            return {}, "The due date is before the start date."
        if "project_budget_hours" in body:
            # projects/project_model.php:48-54 and functions/project.php:268-274
            raw_value = body["project_budget_hours"]
            posted = (
                str(raw_value).strip() if isinstance(raw_value, (str, int, float, bool)) else ""
            )
            budget = _project_budget_hours(posted)
            if posted not in ("", "0") and budget is None:
                return (
                    {},
                    "project_budget_hours is the hours sold for it, such as 40 - "
                    "or empty for no budget.",
                )
            values["project_budget_hours"] = budget
        if "project_manager" in body:
            manager = _intval(body["project_manager"])
            if manager and manager not in self.active_users:
                return (
                    {},
                    "project_manager is an active agent - see technicians/read.php - "
                    "or 0 for none.",
                )
            values["project_manager"] = manager
        if "project_contact_id" in body:
            contact = _intval(body["project_contact_id"])
            if contact:
                match = self._find("contacts", "contact_id", contact)
                if not match or _intval(match.get("contact_client_id", 0)) != client_id:
                    return (
                        {},
                        "project_contact_id isn't one of the client's contacts."
                        if client_id
                        else "An internal project has no client contact.",
                    )
            values["project_contact_id"] = contact
        return values, ""

    def _apply_project_template(
        self, project: dict[str, Any], template_id: int, assign_manager: int, *, source: str
    ) -> int:
        templates = self.project_templates[template_id]
        for item in templates:
            for field in ("phase_id", "project_template_phase_id"):
                if field in item:
                    raise RuntimeError(f"project template field {field} is not modelled")
            for task in item.get("tasks", []):
                for field in ("when_fill_in", "when_value"):
                    if field in task:
                        raise RuntimeError(f"task template field {field} is not modelled")
            agent = (
                _intval(project.get("project_manager", 0))
                if assign_manager
                else _intval(item.get("agent", 0))
            )
            subject = _escape_sql(item.get("subject") or item.get("name") or "")
            if not subject:
                subject = _escape_sql(item.get("name", ""))
            created, _ = self._tickets_create(
                {
                    "ticket_subject": subject,
                    "ticket_details": item.get("details", ""),
                    "ticket_priority": item.get("priority", "Medium"),
                    "ticket_assigned_to": agent,
                    "client_id": project.get("project_client_id", 0),
                    "ticket_project_id": project["project_id"],
                    "ticket_contact_id": project.get("project_contact_id", 0),
                }
            )
            if created.get("success") == "True":
                ticket_id = created["data"][0]["insert_id"]
                for task in sorted(item.get("tasks", []), key=lambda t: _intval(t.get("order", 0))):
                    self._tasks_create(
                        {
                            "ticket_id": ticket_id,
                            "task_name": task.get("name", ""),
                            "task_order": task.get("order", 0),
                        }
                    )
                if project.get("project_contact_id") and self.sms_enabled:
                    self.customer_events.append(
                        {
                            "kind": "sms",
                            "source": source,
                            "project_id": project["project_id"],
                        }
                    )
        return len(templates)

    @staticmethod
    def _project_ref(row: dict[str, Any]) -> str:
        return str(
            row.get("project_reference")
            or f"{row.get('project_prefix', 'PRJ-')}"
            f"{row.get('project_number', row.get('project_id'))}"
        )

    def _phase_for(self, phase_id: int, project_id: int) -> bool:
        # tickets/ticket_model.php:117-134 accepts ticket_project_phase_id and requires the
        # phase to belong to the ticket's project; 0 removes it.
        return any(
            _intval(x.get("project_phase_id")) == phase_id
            and _intval(x.get("project_phase_project_id")) == project_id
            for x in self.rows["project_phases"]
        )

    def _tickets_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tickets/create.php:115-148 stores ticket_client_id and generates ticket_url_key;
        # lines 189-190 add ticket_reference and ticket_url at the response top level.
        subject = _escape_sql(b.get("ticket_subject", ""))
        cid = _intval(b.get("client_id", 0))
        project = _intval(b.get("ticket_project_id", 0))
        ticket_template = _intval(b.get("ticket_template_id", 0))
        if ticket_template:
            raise RuntimeError("tickets/create.php ticket_template_id is not modelled")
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
        phase = _intval(b.get("ticket_project_phase_id", 0))
        if phase and not self._phase_for(phase, project):
            return self._fail(
                f"ticket_project_phase_id {phase} isn't one of the project's phases.",
                400,
            )
        status = _intval(b.get("ticket_status", 0))
        assigned = _intval(b.get("ticket_assigned_to", 0))
        assigned = assigned if assigned in self.active_users else 0
        if status and (status in (4, 5) or status not in self.active_statuses):
            return self._fail(
                f"ticket_status {status} isn't a status a new ticket can have - an active one "
                "other than Resolved and Closed. See Admin > Settings > Tickets > Statuses.",
                400,
            )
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
                "ticket_status": 2 if assigned else 1,
                "ticket_url_key": f"fixture-url-{n}",
                "ticket_url": f"https://fake.invalid/ticket/{n}",
                "ticket_resolved_at": None,
                "ticket_closed_at": None,
                "ticket_assigned_to": assigned,
                "ticket_billable": _intval(b.get("ticket_billable", 0)) if cid else 0,
                "ticket_project_phase_id": phase,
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
        r.update(ticket_reference=self._ticket_ref(row), ticket_url=row["ticket_url"])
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
            "ticket_project_phase_id",
        )
        fields = {key: value for key, value in fields.items() if value is not None}
        # ticket_model.php appends <br>; invalid priority is silently ignored on update.
        if "ticket_details" in fields:
            fields["ticket_details"] = str(fields["ticket_details"]) + "<br>"
        if "ticket_subject" in fields:
            fields["ticket_subject"] = _escape_sql(fields["ticket_subject"])[:500]
        if "ticket_priority" in fields and fields["ticket_priority"] not in (
            "Low",
            "Medium",
            "High",
            "Urgent",
        ):
            fields["ticket_priority"] = row.get("ticket_priority", "Low")
        if "ticket_assigned_to" in fields:
            assigned = _intval(fields["ticket_assigned_to"])
            fields["ticket_assigned_to"] = assigned if assigned in self.active_users else 0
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
        if "ticket_project_phase_id" in fields:
            phase_id = _intval(fields["ticket_project_phase_id"])
            owner = _intval(fields.get("ticket_project_id", row.get("ticket_project_id", 0)))
            if phase_id and not self._phase_for(phase_id, owner):
                return self._fail(
                    f"ticket_project_phase_id {phase_id} isn't one of the project's phases.",
                    400,
                )
            fields["ticket_project_phase_id"] = phase_id
        fields = {k: v for k, v in fields.items() if row.get(k) != v}
        if not fields:
            return self._fail(UPDATE_FAILURE)
        row.update(fields)
        row["ticket_updated_at"] = self._now()
        return self._updated(), 200

    def _tickets_resolve(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tickets/resolve.php:18,36 resolves without checking open tasks and sets status 4.
        row = self._scoped("tickets", "ticket_id", b, exact=True)
        if not row or row.get("ticket_resolved_at"):
            return self._fail(UPDATE_FAILURE)
        row.update(ticket_status=4, ticket_resolved_at=self._now(), ticket_updated_at=self._now())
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
        name = _escape_sql(b.get("task_name", ""))
        if not name.strip():
            return self._fail("A task needs a name - task_name.", 400)
        order = (
            max(
                (
                    _intval(t.get("task_order", 0))
                    for t in self.rows["tasks"]
                    if _intval(t.get("task_ticket_id")) == ticket["ticket_id"]
                ),
                default=0,
            )
            + 1
        )
        row = self._insert(
            "tasks",
            {
                "task_name": name.strip()[:255],
                "task_ticket_id": ticket["ticket_id"],
                "task_order": order,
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
        locked = self._task_edit_lock_message(ticket)
        if locked:
            return self._fail(locked, 400)
        fields = _pick(b, "task_name", "task_order", "task_completion_estimate")
        if not fields:
            return self._fail(
                "Send at least one of task_name, task_order or task_completion_estimate.", 400
            )
        if "task_name" in fields and not _escape_sql(fields["task_name"]):
            return self._fail("A task needs a name - task_name.", 400)
        for key in ("task_order", "task_completion_estimate"):
            if key in fields:
                fields[key] = (
                    _intval(fields[key]) if key == "task_order" else max(0, _intval(fields[key]))
                )
        if "task_name" in fields:
            fields["task_name"] = _escape_sql(fields["task_name"])[:255]
        row.update(fields)
        row["task_updated_at"] = self._now()
        return self._updated(), 200

    def _tasks_complete(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # tasks/complete.php:27-60 defaults completed=true, checks gates and inserts the note.
        row = self._scoped("tasks", "task_id", b, exact=False)
        if not row:
            return self._fail(UPDATE_FAILURE)
        ticket = self._find("tickets", "ticket_id", _intval(row.get("task_ticket_id")))
        if not ticket:
            return self._fail(UPDATE_FAILURE)
        # tasks/complete.php:31-33 only locks a closed ticket, not a resolved one.
        if ticket.get("ticket_closed_at"):
            return self._fail(f"Ticket {self._ticket_ref(ticket)} is closed.", 400)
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
            task_completed_at=self._now() if complete else None,
            task_completed_by=1 if complete else None,
            task_updated_at=self._now(),
        )
        # tasks/complete.php:60 emits this exact internal reply and zero time.
        self._insert(
            "ticket_replies",
            {
                "ticket_reply": ("Completed Task" if complete else "Undo Completed Task")
                + f" - {name}",
                "ticket_reply_time_worked": "00:00:00",
                "ticket_reply_type": "Internal",
                "ticket_reply_by": 1,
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
        locked = self._task_edit_lock_message(ticket)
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
                "approval_url_key": f"fake-approval-{self.ids['task_approvals'] + 1}",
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
        duration = _escape_sql(b.get("ticket_reply_time_worked", "00:00:00"))
        match = re.fullmatch(r"\d{1,3}:[0-5]\d:[0-5]\d", duration)
        if not match:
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
                ticket["ticket_resolved_at"] = self._now()
            if status != old:
                ticket["ticket_updated_at"] = self._now()
                if self.client_notifications_enabled and self._ticket_status_has_recipients(ticket):
                    self.customer_events.append(
                        {
                            "kind": "email",
                            "source": "ticket_status_change",
                            "ticket_id": ticket["ticket_id"],
                        }
                    )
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

    def _ticket_status_has_recipients(self, ticket: dict[str, Any]) -> bool:
        if ticket.get("ticket_contact_id"):
            return True
        if any(
            _intval(cc.get("ticket_cc_ticket_id")) == _intval(ticket.get("ticket_id"))
            for cc in self.rows["ticket_ccs"]
        ):
            return True
        client_id = _intval(ticket.get("ticket_client_id"))
        return bool(
            client_id
            and any(
                _intval(contact.get("contact_client_id")) == client_id
                and _intval(contact.get("contact_id")) != _intval(ticket.get("ticket_contact_id"))
                and contact.get("contact_company_ticket_emails") == "all"
                and not contact.get("contact_archived_at")
                for contact in self.rows["contacts"]
            )
        )

    def _documents_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # documents/create.php:20 inserts document_client_id; client documents show in portal.
        name = str(b.get("document_name", ""))
        content = str(b.get("document_markdown", b.get("document_content", "")))
        # documents/create.php:17 uses PHP empty($name), where the string "0" is empty.
        if not name.strip() or name.strip() == "0" or not content.strip():
            return self._fail(CREATE_FAILURE)
        cid = _intval(b.get("client_id", 0))
        row = self._insert(
            "documents",
            {
                "document_name": _escape_sql(name)[:200],
                "document_description": _escape_sql(b.get("document_description", "")),
                "document_client_id": cid,
                "document_client_visible": 1,
                "document_content": (
                    _markdown_html(content) if b.get("document_markdown") is not None else content
                ),
                "document_content_raw": re.sub(r"<[^>]*>", " ", content).strip(),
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
        fields = {key: value for key, value in fields.items() if value is not None}
        for key in ("document_name", "document_description"):
            if key in fields:
                fields[key] = _escape_sql(fields[key])
        # documents/update.php:50-60 copies original scalar columns to each version.
        old = {k: deepcopy(v) for k, v in row.items() if k != "document_versions"}
        row.setdefault("document_versions", []).append(old)
        if "document_content" in fields:
            fields["document_markdown"] = None
            fields["document_content_raw"] = re.sub(
                r"<[^>]*>", " ", str(fields["document_content"])
            ).strip()
        elif "document_markdown" in fields:
            fields["document_content"] = _markdown_html(str(fields["document_markdown"] or ""))
            fields["document_content_raw"] = str(fields["document_markdown"] or "")
        row.update(fields)
        row["document_updated_at"] = self._now()
        return self._updated(), 200

    def _kb_articles_create(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        # Pinned 26.12.9 api/v1/kb_articles/create.php and kb_article_model.php.
        title = str(b.get("kb_article_title", ""))
        if not title.strip() or len(title) > 200:
            return self._fail("kb_article_title is required and is up to 200 characters.", 400)
        if b.get("kb_article_markdown") is not None and b.get("kb_article_content") is not None:
            return self._fail("Send either Markdown or HTML content.", 400)
        summary = str(b.get("kb_article_summary", ""))
        if len(summary) > 255:
            return self._fail("kb_article_summary is up to 255 characters.", 400)
        review = _intval(b.get("kb_article_review_months", 12))
        if review not in {0, 3, 6, 12, 24}:
            return self._fail("kb_article_review_months is 0, 3, 6, 12 or 24.", 400)
        visibility = str(b.get("kb_article_visibility", "agents")).lower()
        if visibility not in {"agents", "clients", "public"}:
            return self._fail("kb_article_visibility is agents, clients or public.", 400)
        category_id = _intval(b.get("kb_article_category_id", 0))
        if category_id and not any(
            _intval(c.get("category_id")) == category_id
            and str(c.get("category_type", "")).casefold() == "kb"
            for c in self.rows["categories"]
        ):
            return self._fail("kb_article_category_id is not a Knowledge Base category.", 400)
        all_clients = _intval(b.get("kb_article_all_clients", 0)) == 1
        client_ids = [_intval(item) for item in b.get("kb_article_client_ids", [])]
        tag_ids = [_intval(item) for item in b.get("kb_article_client_tag_ids", [])]
        if visibility == "clients" and not (all_clients or client_ids or tag_ids):
            return self._fail("Shared client articles need an audience.", 400)
        if self.api_key_client_ids is not None and any(
            item not in self.api_key_client_ids for item in client_ids
        ):
            return self._fail("The API key user cannot reach one of those clients.", 400)
        published = _intval(b.get("kb_article_published", 0)) == 1
        markdown = b.get("kb_article_markdown")
        content = str(b.get("kb_article_content", ""))
        row = self._insert(
            "kb_articles",
            {
                "kb_article_title": title,
                "kb_article_summary": summary,
                "kb_article_markdown": markdown,
                "kb_article_content": content
                if markdown is None
                else _markdown_html(str(markdown)),
                "kb_article_category_id": category_id,
                "kb_article_review_months": review,
                "kb_article_published_at": self._now() if published else None,
                "kb_article_visibility": visibility,
                "kb_article_all_clients": int(all_clients),
                "kb_article_client_ids": client_ids,
                "kb_article_client_tag_ids": tag_ids,
                "kb_article_archived_at": None,
                "kb_article_created_by": 1,
                "kb_article_updated_by": 1,
            },
        )
        row["tags"] = list(b.get("tags", []))
        return self._created(row["kb_article_id"]), 200

    def _kb_articles_update(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._find("kb_articles", "kb_article_id", _intval(b.get("kb_article_id", 0)))
        if row is None:
            return self._fail(UPDATE_FAILURE)
        if row.get("kb_article_archived_at"):
            return self._fail("That article is archived - unarchive it to change it.", 400)
        fields = {
            key: value
            for key, value in b.items()
            if key
            in {
                "kb_article_title",
                "kb_article_markdown",
                "kb_article_content",
                "kb_article_summary",
                "kb_article_category_id",
                "kb_article_review_months",
                "kb_article_published",
                "kb_article_visibility",
                "kb_article_all_clients",
                "kb_article_client_tag_ids",
                "kb_article_client_ids",
                "tags",
            }
        }
        if not fields:
            return self._fail(UPDATE_FAILURE)
        if "kb_article_title" in fields:
            title = str(fields["kb_article_title"])
            if not title.strip() or len(title) > 200:
                return self._fail("kb_article_title is required and is up to 200 characters.", 400)
            row["kb_article_title"] = title
        if "kb_article_summary" in fields:
            summary = str(fields["kb_article_summary"])
            if len(summary) > 255:
                return self._fail("kb_article_summary is up to 255 characters.", 400)
            row["kb_article_summary"] = summary
        if "kb_article_category_id" in fields:
            row["kb_article_category_id"] = _intval(fields["kb_article_category_id"])
        if "kb_article_review_months" in fields:
            review = _intval(fields["kb_article_review_months"])
            if review not in {0, 3, 6, 12, 24}:
                return self._fail("kb_article_review_months is 0, 3, 6, 12 or 24.", 400)
            row["kb_article_review_months"] = review
        if "kb_article_published" in fields:
            row["kb_article_published_at"] = self._now() if fields["kb_article_published"] else None
        if "kb_article_visibility" in fields:
            visibility = str(fields["kb_article_visibility"]).lower()
            if visibility not in {"agents", "clients", "public"}:
                return self._fail("kb_article_visibility is agents, clients or public.", 400)
            row["kb_article_visibility"] = visibility
        if "kb_article_all_clients" in fields:
            row["kb_article_all_clients"] = int(bool(fields["kb_article_all_clients"]))
        for key, stored_key in (
            ("kb_article_client_tag_ids", "kb_article_client_tag_ids"),
            ("kb_article_client_ids", "kb_article_client_ids"),
        ):
            if key in fields:
                if key in self.ignored_kb_update_fields:
                    continue
                asked = [_intval(item) for item in fields[key]]
                if key == "kb_article_client_ids":
                    # The real API preserves audience assignments hidden from this API key.
                    hidden = [
                        item
                        for item in row.get(stored_key, [])
                        if self.api_key_client_ids is not None
                        and _intval(item) not in self.api_key_client_ids
                    ]
                    asked = list(dict.fromkeys([*asked, *hidden]))
                row[stored_key] = asked
        if "kb_article_markdown" in fields:
            row["kb_article_markdown"] = str(fields["kb_article_markdown"])
            row["kb_article_content"] = _markdown_html(row["kb_article_markdown"])
        elif "kb_article_content" in fields:
            row["kb_article_markdown"] = None
            row["kb_article_content"] = str(fields["kb_article_content"])
        if "tags" in fields and "tags" not in self.ignored_kb_update_fields:
            row["tags"] = list(fields["tags"])
        row["kb_article_updated_at"] = self._now()
        row["kb_article_updated_by"] = 1
        return self._updated(), 200

    def _kb_articles_archive(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._find("kb_articles", "kb_article_id", _intval(b.get("kb_article_id", 0)))
        if row is None:
            return self._fail(UPDATE_FAILURE)
        if row.get("kb_article_archived_at"):
            return self._fail("That article is archived already.", 400)
        row["kb_article_archived_at"] = self._now()
        row["kb_article_updated_at"] = self._now()
        return self._updated(), 200

    def _kb_articles_unarchive(self, b: dict[str, Any]) -> tuple[dict[str, Any], int]:
        row = self._find("kb_articles", "kb_article_id", _intval(b.get("kb_article_id", 0)))
        if row is None:
            return self._fail(UPDATE_FAILURE)
        if not row.get("kb_article_archived_at"):
            return self._fail("That article isn't archived.", 400)
        row["kb_article_archived_at"] = None
        row["kb_article_updated_at"] = self._now()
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
        record = dict(values)
        now = self._now()
        timestamp_names = {
            "tickets": "ticket",
            "projects": "project",
            "tasks": "task",
            "documents": "document",
            "ticket_replies": "ticket_reply",
        }
        prefix = timestamp_names.get(table)
        if prefix:
            record.setdefault(f"{prefix}_created_at", now)
            record.setdefault(f"{prefix}_updated_at", None)
        if table == "tickets":
            record.setdefault("ticket_prefix", "TKT-")
            record.setdefault("ticket_number", self.ids[table] + 1)
            record.setdefault("ticket_created_at", now)
        if table == "projects":
            record.setdefault("project_prefix", "PRJ-")
            record.setdefault("project_number", self.ids[table] + 1)
        return self.seed(table, **record)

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
        return str(
            row.get("ticket_reference")
            or f"{row.get('ticket_prefix', 'TKT-')}{row.get('ticket_number', row.get('ticket_id'))}"
        )

    @classmethod
    def _task_edit_lock_message(cls, ticket: dict[str, Any] | None) -> str:
        if ticket and ticket.get("ticket_closed_at"):
            return f"Ticket {cls._ticket_ref(ticket)} is closed."
        if ticket and ticket.get("ticket_resolved_at"):
            return f"Ticket {cls._ticket_ref(ticket)} is resolved - reopen it to change its tasks."
        return ""


_NUMERIC = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")


def _project_budget_hours(posted: str) -> float | None:
    """functions/project.php:268-274: comma as decimal point, zero or less is NULL, two
    decimals (half away from zero), capped at 999999."""
    text = posted.replace(",", ".").strip()
    if not text or not _NUMERIC.fullmatch(text) or float(text) <= 0:
        return None
    rounded = Decimal(repr(float(text))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return min(999999.0, float(rounded))


def _escape_sql(value: Any) -> str:
    """functions/sanitize.php:22-40 strips tags and trims scalar input."""
    text = str(value) if isinstance(value, (str, int, float, bool)) else ""
    # PHP strip_tags treats < followed by a non-space as a tag start even without >.
    return re.sub(r"<[^>\s][^>]*>?", "", text).strip()


def _markdown_html(value: str) -> str:
    return "<p>" + value.replace("\r\n", "\n").replace("\n", "<br>") + "</p>"


def _pick(source: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: source[k] for k in keys if k in source}


def _stringify_read_rows(payload: dict[str, Any]) -> dict[str, Any]:
    """Match ITFlow's string representation for every scalar in read entities."""
    result = deepcopy(payload)
    if isinstance(result.get("count"), (int, float)) and not isinstance(result.get("count"), bool):
        result["count"] = str(result["count"])
    rows = result.get("data")
    if isinstance(rows, list):
        result["data"] = [_stringify_numeric_scalars(row) for row in rows]
    return result


def _stringify_numeric_scalars(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return [_stringify_numeric_scalars(item) for item in value]
    if isinstance(value, dict):
        return {key: _stringify_numeric_scalars(item) for key, item in value.items()}
    return value


def _intval(value: Any) -> int:
    match = re.match(r"^[\s]*([+-]?\d+)", str(value if value is not None else ""))
    return int(match.group(1)) if match else 0


def _php_empty(value: Any) -> bool:
    return (
        value is None or value is False or value == 0 or value == "" or value == "0" or value == []
    )
