from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from miautrix_itflow_mcp.panel import Panel, password_hash
from miautrix_itflow_mcp.server import create_http_app
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

KEY = b"fake-panel-session-key-material-32b"
PASSWORD = "fake-panel-password-that-is-long-enough"
ORIGIN = "https://panel.example.test"


@asynccontextmanager
async def _panel(tmp_path) -> AsyncIterator[tuple[AdminStorage, Panel, httpx.AsyncClient]]:
    database = Database(tmp_path / "panel.sqlite3")
    await database.start()
    admin = AdminStorage(database, KEY)
    await admin.create_admin("alpha", "alpha@example.test", password_hash(PASSWORD))
    panel = Panel(admin)
    app = Starlette(routes=panel.routes())
    app.state.allowed_origins = (ORIGIN,)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        yield admin, panel, client
    await database.close()


async def _login(
    client: httpx.AsyncClient, username: str = "alpha", password: str = PASSWORD
) -> str:
    response = await client.post(
        "/login",
        data={"username": username, "password": password},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


def _csrf(token: str) -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": token}


@pytest.mark.anyio
async def test_panel_auth_cookie_sessions_csrf_and_restart(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, panel, client):
        assert (await client.get("/login")).status_code == 200
        assert (await client.get("/api/users")).status_code == 401
        assert (await client.get("/api/audit")).status_code == 401
        assert (await client.get("/api/unknown")).status_code == 401
        token = await _login(client)
        cookie = client.cookies.get("mcp_admin_session")
        assert cookie
        set_cookie = client.cookies.jar
        assert any(
            item.name == "mcp_admin_session"
            and item.has_nonstandard_attr("HttpOnly")
            and item.secure
            and item.get_nonstandard_attr("SameSite") == "strict"
            for item in set_cookie
        )
        assert (await client.get("/api/users")).status_code == 200
        assert (
            await client.patch("/api/users/alpha/email", json={"email": "new@example.test"})
        ).status_code == 401
        header_only = await client.patch(
            "/api/users/alpha/email",
            json={"email": "new@example.test"},
            headers=_csrf(token),
        )
        assert header_only.status_code == 401
        assert (
            await client.patch(
                "/api/users/alpha/email",
                json={"email": "new@example.test", "csrf_token": token},
                headers=_csrf(token),
            )
        ).status_code == 200
        session_id = next(iter(panel._sessions))
        logout = await client.post("/logout", json={"csrf_token": token}, headers=_csrf(token))
        assert logout.status_code == 200
        assert session_id not in panel._sessions
        logout_event = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT actor,action,source FROM admin_audit WHERE action='admin.logout'"
            ).fetchone()
        )
        assert logout_event[1] == "admin.logout" and logout_event[2] == "127.0.0.1"
        await _login(client)
        session_id = next(iter(panel._sessions))
        panel._sessions[session_id].touched -= 31 * 60
        assert (await client.get("/api/users")).status_code == 401
        assert session_id not in panel._sessions
        await _login(client)
        absolute_id = next(iter(panel._sessions))
        panel._sessions[absolute_id].created -= 8 * 60 * 60 + 1
        assert (await client.get("/api/users")).status_code == 401
        assert absolute_id not in panel._sessions


@pytest.mark.anyio
async def test_public_reply_settings_require_login_csrf_and_save_atomically(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        assert (await client.get("/api/public-replies")).status_code == 401
        valid_unauthenticated_patch = {
            "enabled": False,
            "company_name": "",
            "client_ids": [],
            "ticket_cooldown_minutes": 10,
            "client_daily_limit": 20,
            "identity_permissions": {},
        }
        assert (
            await client.patch("/api/public-replies", json=valid_unauthenticated_patch)
        ).status_code == 401
        await admin.create_identity("agent-a", "orchestrator", [1], [], None, "alpha", "test")
        csrf = await _login(client)
        assert (await client.get("/api/public-replies")).status_code == 200
        malformed = await client.patch("/api/public-replies", content=b"{", headers=_csrf(csrf))
        # The existing double-submit guard rejects malformed JSON before the handler
        # can parse it because the body cannot carry the required CSRF token.
        assert malformed.status_code == 401
        before = await admin.load_settings_mapping()
        proposal = {
            "enabled": True,
            "company_name": "  Example Company  ",
            "client_ids": [],
            "ticket_cooldown_minutes": 10,
            "client_daily_limit": 20,
            "identity_permissions": {"agent-a": True},
            "csrf_token": csrf,
        }
        no_csrf = await client.patch(
            "/api/public-replies", json={k: v for k, v in proposal.items() if k != "csrf_token"}
        )
        assert no_csrf.status_code == 401
        headers = _csrf(csrf)
        saved = await client.patch("/api/public-replies", json=proposal, headers=headers)
        assert saved.status_code == 200
        config = (await client.get("/api/public-replies")).json()["public_replies"]
        assert config["public_reply_enabled"] is True
        assert config["public_reply_company_name"] == "Example Company"
        assert config["identity_permissions"] == [
            {"name": "agent-a", "identity_enabled": True, "enabled": True}
        ]

        invalid = {**proposal, "company_name": "Changed", "client_ids": [-1]}
        rejected = await client.patch("/api/public-replies", json=invalid, headers=headers)
        assert rejected.status_code == 400
        unknown_identity = {**proposal, "identity_permissions": {"unknown": True}}
        rejected_identity = await client.patch(
            "/api/public-replies", json=unknown_identity, headers=headers
        )
        assert rejected_identity.status_code == 400
        unknown_field = {**proposal, "freeform_signature": "not allowed"}
        rejected_field = await client.patch(
            "/api/public-replies", json=unknown_field, headers=headers
        )
        assert rejected_field.status_code == 400

        after = await admin.load_settings_mapping()
        assert after == {
            **before,
            **{key: value for key, value in after.items() if key.startswith("public_reply_")},
        }
        audit = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT action,detail_json FROM admin_audit "
                "WHERE action='public_reply.settings_updated'"
            ).fetchall()
        )
        assert len(audit) == 1
        assert "Example Company" not in audit[0][1]
        assert "freeform_signature" not in audit[0][1]


@pytest.mark.anyio
async def test_public_reply_metrics_show_aggregate_decisions_without_content(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        await admin.create_identity("agent-a", "orchestrator", [1], [], None, "alpha", "test")
        await _login(client)
        now = datetime.now(UTC) - timedelta(minutes=2)
        await admin.evaluate_public_reply_rate(
            "agent-a", 12, 44, now, ticket_cooldown_minutes=10, client_daily_limit=20
        )
        await admin.evaluate_public_reply_rate(
            "agent-a",
            12,
            44,
            now + timedelta(minutes=1),
            ticket_cooldown_minutes=10,
            client_daily_limit=20,
        )
        await admin.database.admin_write(
            lambda db: db.executemany(
                "INSERT INTO public_reply_rate_events(identity_name,client_id,ticket_id,"
                "occurred_at_utc,decision,reason_code) VALUES(?,?,?,?,?,?)",
                [
                    (
                        "agent-a",
                        12,
                        45,
                        (now - timedelta(days=31)).isoformat(),
                        "accepted",
                        None,
                    ),
                    (
                        "agent-a",
                        12,
                        46,
                        (now + timedelta(days=1)).isoformat(),
                        "rejected",
                        "client_daily_limit",
                    ),
                ],
            )
        )
        response = await client.get("/api/public-replies")
        assert response.status_code == 200
        body = response.json()["public_replies"]
        assert body["rate_decisions_30d"] == [
            {"decision": "accepted", "reason": None, "count": 1},
            {"decision": "rejected", "reason": "ticket_cooldown", "count": 1},
        ]
        assert "12" not in str(body) and "44" not in str(body)
        assert "message" not in str(body).lower()


@pytest.mark.anyio
async def test_identity_issuance_and_rotation_keep_login_csrf_and_one_time_read_guards(
    tmp_path,
) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        create = {"name": "fake-agent", "role": "reader", "client_ids": [0]}
        assert (await client.post("/api/identities", json=create)).status_code == 401
        assert (await client.post("/api/identities/fake-agent/token", json={})).status_code == 401
        await admin.create_identity("fake-agent", "reader", [0], None, None, "alpha", "test")
        csrf = await _login(client)
        headers = _csrf(csrf)
        create_rejected = await client.post("/api/identities", json=create, headers=headers)
        assert create_rejected.status_code == 401
        rotate_rejected = await client.post(
            "/api/identities/fake-agent/token", json={}, headers=headers
        )
        assert rotate_rejected.status_code == 401
        listed = await client.get("/api/identities")
        assert listed.status_code == 200
        assert "token" not in listed.text
        assert "token_sha256" not in listed.text


@pytest.mark.anyio
async def test_process_restart_discards_sessions(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _old_panel, client):
        await _login(client)
        cookie = client.cookies.get("mcp_admin_session")
        assert cookie
        restarted_app = Starlette(routes=Panel(admin).routes())
        restarted_app.state.allowed_origins = (ORIGIN,)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted_app), base_url=ORIGIN
        ) as restarted_client:
            restarted_client.cookies.set("mcp_admin_session", cookie)
            assert (await restarted_client.get("/api/users")).status_code == 401


@pytest.mark.anyio
async def test_sixth_failed_login_is_blocked_without_password_or_length_audit(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, panel, client):
        for _ in range(5):
            response = await client.post(
                "/login",
                data={"username": "alpha", "password": "incorrect-password-long-enough"},
                headers={"Origin": ORIGIN},
            )
            assert response.status_code == 401
        count_before = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM admin_audit WHERE action='admin.login_failed'"
            ).fetchone()[0]
        )
        sixth = await client.post(
            "/login",
            data={"username": "alpha", "password": "incorrect-password-long-enough"},
            headers={"Origin": ORIGIN},
        )
        count_after = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM admin_audit WHERE action='admin.login_failed'"
            ).fetchone()[0]
        )
        assert sixth.status_code == 401
        assert count_before == count_after == 5
        audit = await admin.database.admin_read(
            lambda db: [row[0] for row in db.execute("SELECT detail_json FROM admin_audit")]
        )
        assert all("incorrect-password-long-enough" not in item for item in audit)
        assert "31" not in json.dumps(audit)
        assert panel._failures


@pytest.mark.anyio
async def test_user_view_shows_safe_last_failed_attempt_and_memory_counter(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, panel, client):
        await admin.create_admin("beta", "beta@example.test", password_hash(PASSWORD))
        for _ in range(5):
            await client.post(
                "/login",
                data={"username": "alpha", "password": "incorrect-password-long-enough"},
                headers={"Origin": ORIGIN},
            )
        other_address = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client._transport.app, client=("127.0.0.2", 1234)),
            base_url=ORIGIN,
        )
        try:
            await _login(other_address, "beta")
            users = (await other_address.get("/api/users")).json()["users"]
            alpha = next(user for user in users if user["username"] == "alpha")
            assert alpha["failed_attempts"] == 5
            assert alpha["blocked"]
            assert alpha["blocked_until"]
            assert alpha["last_failed_at"]
            assert alpha["last_failed_source"] == "127.0.0.1"
            assert "password_hash" not in json.dumps(alpha)
            assert panel._failures
        finally:
            await other_address.aclose()


@pytest.mark.anyio
async def test_password_reset_invalidates_all_sessions_and_is_audited(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        token_a = await _login(client)
        client_b = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client._transport.app), base_url=ORIGIN
        )
        try:
            token_b = await _login(client_b)
            response = await client.post(
                "/api/users/alpha/password",
                json={
                    "password": "fake-reset-password-that-is-long-enough",
                    "csrf_token": token_a,
                },
                headers=_csrf(token_a),
            )
            assert response.status_code == 200
            assert (await client.get("/api/users")).status_code == 401
            assert (await client_b.get("/api/users")).status_code == 401
            record = await admin.database.admin_read(
                lambda db: db.execute(
                    "SELECT actor,action,source,detail_json FROM admin_audit "
                    "WHERE action='admin.password_reset'"
                ).fetchone()
            )
            assert record[1:] == (
                "admin.password_reset",
                "127.0.0.1",
                '{"username": "alpha"}',
            )
            assert token_b
            await _login(client, password="fake-reset-password-that-is-long-enough")
            user = (await client.get("/api/users")).json()["users"][0]
            assert user["last_password_reset_by"] == "alpha"
            assert user["last_password_reset_at"]
        finally:
            await client_b.aclose()


@pytest.mark.anyio
async def test_delete_self_last_admin_and_concurrent_last_admin_guard(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        token = await _login(client)
        self_delete = await client.request(
            "DELETE", "/api/users/alpha", json={"csrf_token": token}, headers=_csrf(token)
        )
        assert self_delete.status_code == 409
        await admin.create_admin("beta", "beta@example.test", password_hash(PASSWORD))

        class BarrierPanel(Panel):
            def __init__(self, storage: AdminStorage) -> None:
                super().__init__(storage)
                self.entered = 0
                self.both_authorized = asyncio.Event()

            async def delete_administrator(self, actor: str, username: str, source: str) -> None:
                self.entered += 1
                if self.entered == 2:
                    self.both_authorized.set()
                await self.both_authorized.wait()
                await super().delete_administrator(actor, username, source)

        barrier_panel = BarrierPanel(admin)
        app = Starlette(routes=barrier_panel.routes())
        app.state.allowed_origins = (ORIGIN,)
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url=ORIGIN) as alpha_client,
            httpx.AsyncClient(transport=transport, base_url=ORIGIN) as beta_client,
        ):
            alpha_token = await _login(alpha_client, "alpha")
            beta_token = await _login(beta_client, "beta")
            alpha_delete = alpha_client.request(
                "DELETE",
                "/api/users/beta",
                json={"csrf_token": alpha_token},
                headers=_csrf(alpha_token),
            )
            beta_delete = beta_client.request(
                "DELETE",
                "/api/users/alpha",
                json={"csrf_token": beta_token},
                headers=_csrf(beta_token),
            )
            responses = await asyncio.gather(alpha_delete, beta_delete)
        assert sorted(response.status_code for response in responses) == [200, 409]
        remaining = await admin.database.admin_read(
            lambda db: db.execute("SELECT count(*) FROM admin_users WHERE enabled=1").fetchone()[0]
        )
        assert remaining == 1
        audit = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT actor,action,source,detail_json FROM admin_audit "
                "WHERE action='admin.deleted'"
            ).fetchall()
        )
        assert len(audit) == 1
        assert audit[0][1] == "admin.deleted" and audit[0][2] == "127.0.0.1"
        assert "password_hash" not in audit[0][3]
        rejected = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT count(*) FROM admin_audit WHERE action='admin.delete_rejected'"
            ).fetchone()[0]
        )
        assert rejected == 2


@pytest.mark.anyio
async def test_audit_view_is_paginated_and_never_returns_itflow_content(tmp_path) -> None:
    marker = "FAKE ticket body that must never reach the panel"
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        token = await _login(client)

        def seed(db: sqlite3.Connection) -> None:
            for number in range(3):
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (f"2026-12-13T00:00:0{number}Z", "installer", "test.action", "127.0.0.1", "{}"),
                )
            db.execute(
                "INSERT INTO operations(identity,operation_id,tool,payload_hash,result_json,status,"
                "created_at,updated_at,client_id) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "alpha",
                    "fake-op-0001",
                    "read_ticket",
                    "fake-hash",
                    marker,
                    "succeeded",
                    "now",
                    "now",
                    0,
                ),
            )
            db.execute(
                "INSERT INTO audit(timestamp,identity,tool,outcome,duration_ms) VALUES(?,?,?,?,?)",
                ("now", "alpha", "read_ticket", "succeeded", 1),
            )
            for number in range(3):
                db.execute(
                    "INSERT INTO audit(timestamp,identity,tool,outcome,duration_ms) "
                    "VALUES(?,?,?,?,?)",
                    (f"2026-12-13T00:00:0{number}Z", "alpha", "read_ticket", "succeeded", 1),
                )

        await admin.database.admin_write(seed)
        response = await client.get("/api/audit?limit=2&offset=1")
        assert response.status_code == 200
        data = response.json()
        assert len(data["admin"]) == 2
        assert len(data["operations"]) == 2
        assert marker not in response.text
        assert marker not in (await client.get("/api/users")).text
        for path in ("/", "/static/panel.css", "/static/panel.js", "/api/session"):
            assert marker not in (await client.get(path)).text
        view_actions = await admin.database.admin_read(
            lambda db: {
                row[0]
                for row in db.execute(
                    "SELECT action FROM admin_audit WHERE action IN "
                    "('admin.audit_viewed','admin.users_listed')"
                ).fetchall()
            }
        )
        assert view_actions == {"admin.audit_viewed", "admin.users_listed"}
        user = (await client.get("/api/users")).json()["users"][0]
        assert user["created_by"] == "installer"
        assert user["last_login_at"]
        assert user["active_sessions"] == 1
        assert token


@pytest.mark.anyio
async def test_audit_search_filters_both_sources_before_server_pagination(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        await _login(client)
        assert (await client.get("/api/audit?search=needle-in-url")).status_code == 400

        def seed(db: sqlite3.Connection) -> None:
            for index in range(3):
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        f"2026-12-13T00:00:0{index}Z",
                        f"owner-search-beacon-{index}",
                        "settings.updated",
                        "127.0.0.1",
                        "{}",
                    ),
                )
            for index in range(2):
                db.execute(
                    "INSERT INTO audit(timestamp,identity,tool,outcome,duration_ms) "
                    "VALUES(?,?,?,?,?)",
                    (
                        f"2026-12-13T00:01:0{index}Z",
                        "worker",
                        f"search-beacon-tool-{index}",
                        "succeeded",
                        1,
                    ),
                )
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                ("now", "other-owner", "settings.updated", "127.0.0.1", "{}"),
            )
            db.execute(
                "INSERT INTO audit(timestamp,identity,tool,outcome,duration_ms) VALUES(?,?,?,?,?)",
                ("now", "other-worker", "other-tool", "succeeded", 1),
            )

        await admin.database.admin_write(seed)
        first = await client.post("/api/audit?limit=1&offset=0", json={"search": "search-beacon"})
        assert first.status_code == 200
        page = first.json()
        assert len(page["admin"]) == len(page["operations"]) == 1
        assert page["page"]["admin_total"] == 3
        assert page["page"]["operations_total"] == 2
        assert "search-beacon" not in str(first.request.url)
        assert set(page["page"]) == {"limit", "offset", "admin_total", "operations_total"}

        second = await client.post("/api/audit?limit=1&offset=1", json={"search": "search-beacon"})
        assert second.status_code == 200
        assert second.json()["admin"][0]["actor"] != page["admin"][0]["actor"]
        assert second.json()["operations"][0]["tool"] != page["operations"][0]["tool"]
        query_audit = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit WHERE action='admin.audit_viewed' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        )
        assert "search-beacon" not in query_audit


@pytest.mark.anyio
async def test_email_change_is_audited_and_user_data_has_no_hash(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        token = await _login(client)
        response = await client.patch(
            "/api/users/alpha/email",
            json={"email": "updated@example.test", "csrf_token": token},
            headers=_csrf(token),
        )
        assert response.status_code == 200
        assert "password_hash" not in (await client.get("/api/users")).text
        event = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT actor,action,source,detail_json FROM admin_audit "
                "WHERE action='admin.email_changed'"
            ).fetchone()
        )
        assert event[0] == "alpha" and event[1] == "admin.email_changed"
        assert event[2] == "127.0.0.1" and "password_hash" not in event[3]


@pytest.mark.anyio
async def test_panel_and_mcp_authentication_are_independent(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, _client):

        class FakeMCP:
            def streamable_http_app(self, **_kwargs: Any) -> Starlette:
                async def mcp_endpoint(_request):
                    return JSONResponse({"ok": True})

                return Starlette(routes=[Route("/mcp", mcp_endpoint, methods=["POST"])])

        from miautrix_itflow_mcp.config import TokenCredential

        settings = SimpleNamespace(
            bind="127.0.0.1",
            allowed_hosts=("panel.example.test",),
            allowed_origins=(ORIGIN,),
            allowed_sources=(),
            gui_enabled=True,
            credentials=(
                TokenCredential("mcp-client", hashlib.sha256(b"valid-mcp-token").hexdigest()),
            ),
        )
        app = create_http_app(FakeMCP(), settings, admin_storage=admin)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            login = await client.post(
                "/login",
                data={"username": "alpha", "password": PASSWORD},
                headers={"Origin": ORIGIN},
            )
            assert login.status_code == 200
            cookie = client.cookies.get("mcp_admin_session")
            assert cookie
            async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as cookie_client:
                cookie_client.cookies.set("mcp_admin_session", cookie)
                no_bearer = await cookie_client.post("/mcp")
                assert no_bearer.status_code == 401
            async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as bearer_client:
                bearer_only = await bearer_client.get(
                    "/api/users", headers={"Authorization": "Bearer invalid"}
                )
                assert bearer_only.status_code == 401
                valid_bearer = await bearer_client.get(
                    "/api/users", headers={"Authorization": "Bearer valid-mcp-token"}
                )
                assert valid_bearer.status_code == 401


@pytest.mark.anyio
async def test_panel_has_no_user_creation_route(tmp_path) -> None:
    async with _panel(tmp_path) as (_admin, _panel_impl, client):
        token = await _login(client)
        response = await client.post(
            "/api/users",
            json={"username": "new-admin", "password": PASSWORD},
            headers=_csrf(token),
        )
        assert response.status_code == 404


@pytest.mark.anyio
async def test_source_filter_rejects_panel_request_before_authentication(tmp_path) -> None:
    async with _panel(tmp_path) as (admin, _panel_impl, _client):

        class FakeMCP:
            def streamable_http_app(self, **_kwargs: Any) -> Starlette:
                return Starlette()

        settings = SimpleNamespace(
            bind="127.0.0.1",
            allowed_hosts=("panel.example.test",),
            allowed_origins=(ORIGIN,),
            allowed_sources=(ipaddress.ip_network("10.20.0.0/16"),),
            gui_enabled=True,
            credentials=(),
        )
        app = create_http_app(FakeMCP(), settings, admin_storage=admin)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.21.0.4", 1234)),
            base_url=ORIGIN,
        ) as outside:
            response = await outside.get("/api/users")
        assert response.status_code == 403
        assert response.content == b""


@pytest.mark.anyio
async def test_no_http_verb_creates_a_panel_user(tmp_path) -> None:
    """D-60: the panel provisions nobody. The installer subcommand is the only way in."""
    async with _panel(tmp_path) as (_admin, _panel_impl, client):
        token = await _login(client)
        payload = {
            "csrf_token": token,
            "username": "gamma",
            "password": PASSWORD,
            "email": "gamma@example.test",
        }
        for path in ("/api/users", "/api/users/gamma", "/api/users/gamma/create"):
            for method in ("POST", "PATCH"):
                response = await client.request(method, path, json=payload, headers=_csrf(token))
                assert response.status_code in {401, 404}, (method, path)
        listing = await client.get("/api/users", headers={"Origin": ORIGIN})
        assert [user["username"] for user in listing.json()["users"]] == ["alpha"]


@pytest.mark.anyio
async def test_a_bodiless_delete_is_refused_because_csrf_needs_the_body_token(tmp_path) -> None:
    """CSRF is required in the header AND the body, so a request with no body cannot pass.

    DELETE is offered and works when it carries a JSON body with the token, which is what
    the guard test above uses. What fails is a DELETE with no body at all: it gets 401 even
    from a caller holding a valid session and a valid header token. That is the CSRF rule
    doing its job, not an authorization fault, and this test pins the distinction so nobody
    "fixes" it later by accepting a header-only token.
    """
    async with _panel(tmp_path) as (admin, _panel_impl, client):
        await admin.create_admin("beta", "beta@example.test", password_hash(PASSWORD))
        token = await _login(client)
        bodiless = await client.request("DELETE", "/api/users/beta", headers=_csrf(token))
        assert bodiless.status_code == 401
        with_body = await client.request(
            "DELETE", "/api/users/beta", json={"csrf_token": token}, headers=_csrf(token)
        )
        assert with_body.status_code == 200
        listing = await client.get("/api/users", headers={"Origin": ORIGIN})
        assert [user["username"] for user in listing.json()["users"]] == ["alpha"]
