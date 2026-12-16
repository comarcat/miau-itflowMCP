"""Session authentication and administrative HTTP routes for the local panel."""

from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from . import __version__
from .config import (
    DEFAULT_TOKEN_DAYS,
    MAX_TOKEN_DAYS,
    ConfigError,
    validate_identity_mapping,
)
from .endpoints import ReadEndpoint
from .errors import AppError, ErrorCode
from .models import Identity, Role, ToolName, tools_for_identity
from .observability import diagnostic_bundle, resolve_log_format
from .runtime import RuntimeSnapshot

if TYPE_CHECKING:
    from .storage.admin import AdminStorage

_COOKIE = "mcp_admin_session"
_IDLE_SECONDS = 30 * 60
_ABSOLUTE_SECONDS = 8 * 60 * 60
_PASSWORD_BYTES = 16
_SCRYPT_N = 1 << 15
_SCRYPT_R = 8
_SCRYPT_P = 1


def password_hash(password: str) -> str:
    """Hash a panel password using the single supported scrypt format."""
    if len(password) < _PASSWORD_BYTES:
        raise ValueError("Password must contain at least 16 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=64 * 1024 * 1024,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, MemoryError):
        return False


def _verify_unknown_password(password: str) -> bool:
    """Spend the same scrypt work for an unknown username without a dummy account."""
    salt = secrets.token_bytes(16)
    actual = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=64,
        maxmem=64 * 1024 * 1024,
    )
    return hmac.compare_digest(actual, secrets.token_bytes(64))


def _tool_list(body: Mapping[str, object], key: str) -> list[str] | None:
    """Read a per-tool allowlist or denial from a request body (I07).

    Absent or null means "not stated". The names are not checked here: they are checked
    by ``validate_identity_mapping`` along with everything else, so there is one place
    that decides what a tool name is, and the panel cannot drift from the file loader.

    Raises ValueError when the value is not a list of strings, which the route turns
    into a 400.
    """
    raw = body.get(key)
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"{key} must be a list of tool names.")
    return [str(item) for item in raw]


def _effective_tools(
    role: str, allowed_json: str | None, denied_json: str | None
) -> list[str] | None:
    """The tool names an identity can actually call, for the panel to show (W09).

    An operator reading the panel should not have to intersect a role with an allowlist
    and subtract a denial in their head, because that arithmetic is exactly where a
    narrowing mistake hides. This asks ``tools_for_identity`` itself, so the column can
    never disagree with the policy that answers the live request.

    Returns None when the stored row cannot be read as an identity at all -- an unknown
    role or an unknown tool name, which a hand-edited database could hold. The panel then
    shows nothing rather than a set it only guessed at.
    """
    try:
        identity = Identity(
            name="",
            role=Role(role),
            client_ids=frozenset(),
            allowed_tools=(
                frozenset(ToolName(name) for name in json.loads(allowed_json))
                if allowed_json
                else None
            ),
            denied_tools=(
                frozenset(ToolName(name) for name in json.loads(denied_json))
                if denied_json
                else frozenset()
            ),
        )
    except ValueError:
        return None
    return sorted(tool.value for tool in tools_for_identity(identity))


def _expiry_days(body: Mapping[str, object]) -> int | None:
    """Read the requested token term from a request body (I06).

    Three answers are possible and all three are explicit. Absent means the owner's
    default of ninety days. A number means that many days. ``never_expires: true`` means
    no deadline at all, and only that spelling will do: a client cannot ask for a token
    that never expires by sending a blank field, a zero or a null, because each of those
    is what a broken form sends. The panel pairs the flag with a warning the operator has
    to confirm, so a token without a deadline is always somebody's decision.

    Raises ValueError on anything else, which the routes turn into a 400.
    """
    if body.get("never_expires") is True:
        if body.get("expires_in_days") is not None:
            # A term and "never" together is a contradiction, most likely a form that
            # kept a stale value. Refusing is safer than picking one of the two.
            raise ValueError("A term and never_expires cannot both be given.")
        return None
    if "never_expires" in body and body["never_expires"] not in (False, None):
        raise ValueError("never_expires must be a boolean.")
    raw = body.get("expires_in_days")
    if raw is None:
        return DEFAULT_TOKEN_DAYS
    # bool is an int in Python; True would silently mean "one day".
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("expires_in_days must be a whole number of days.")
    if not 1 <= raw <= MAX_TOKEN_DAYS:
        raise ValueError(f"expires_in_days must be between 1 and {MAX_TOKEN_DAYS}.")
    return raw


@dataclass(slots=True)
class _Session:
    session_id: str
    username: str
    csrf: str
    created: float
    touched: float
    version: int


class Panel:
    """Own in-memory sessions and login throttling for one process lifetime."""

    def __init__(self, admin: AdminStorage) -> None:
        self.admin = admin
        self._sessions: dict[str, _Session] = {}
        self._failures: dict[tuple[str, str], tuple[int, float]] = {}
        self._lock = asyncio.Lock()
        self._configuration_lock = asyncio.Lock()

    def _sign(self, session_id: str) -> str:
        signature = hmac.digest(self.admin.secret_key, session_id.encode(), "sha256")
        return f"{session_id}.{base64.urlsafe_b64encode(signature).decode().rstrip('=')}"

    def _decode_cookie(self, value: str) -> str | None:
        try:
            session_id, signature = value.split(".", 1)
            expected = self._sign(session_id).split(".", 1)[1]
            if not hmac.compare_digest(signature, expected):
                return None
            return session_id
        except (ValueError, TypeError):
            return None

    def _set_cookie(self, response: Response, session: _Session) -> None:
        response.set_cookie(
            _COOKIE,
            self._sign(session.session_id),
            httponly=True,
            secure=True,
            samesite="strict",
            path="/",
            max_age=_ABSOLUTE_SECONDS,
        )

    async def session(self, request: Request, *, touch: bool = True) -> _Session | None:
        value = request.cookies.get(_COOKIE, "")
        session_id = self._decode_cookie(value)
        if session_id is None:
            return None
        now = time.monotonic()
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if now - session.touched >= _IDLE_SECONDS or now - session.created >= _ABSOLUTE_SECONDS:
                self._sessions.pop(session_id, None)
                return None
            rows = await self.admin.database.admin_read(
                lambda db: db.execute(
                    "SELECT username,enabled,session_version FROM admin_users",
                ).fetchall()
            )
            if rows is not None:
                row: sqlite3.Row | None = next(
                    (
                        item
                        for item in rows
                        if hmac.compare_digest(str(item[0]).encode(), session.username.encode())
                    ),
                    None,
                )
            else:
                row = None
            if row is None or not row[1] or int(row[2]) != session.version:
                self._sessions.pop(session_id, None)
                return None
            if touch:
                session.touched = now
            return session

    def invalidate_user_sessions(self, username: str) -> None:
        for session_id, session in tuple(self._sessions.items()):
            if hmac.compare_digest(session.username, username):
                self._sessions.pop(session_id, None)

    @staticmethod
    def _clear_cookie(response: Response) -> Response:
        response.delete_cookie(_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return response

    async def login(self, request: Request) -> Response:
        if not await self._origin_ok(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        form = parse_qs(
            (await request.body()).decode("utf-8", errors="ignore"), keep_blank_values=True
        )
        username = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if len(password) < _PASSWORD_BYTES:
            password = "\0" * _PASSWORD_BYTES
            valid_length = False
        else:
            valid_length = True
        address = request.client.host if request.client else "unknown"
        now = time.monotonic()
        username_key = hmac.digest(
            self.admin.secret_key, username.casefold().encode(), "sha256"
        ).hex()
        key_user = ("user", username_key)
        key_address = ("address", address)
        async with self._lock:
            user_state = self._failures.get(key_user, (0, 0.0))
            address_state = self._failures.get(key_address, (0, 0.0))
            if now < max(user_state[1], address_state[1]):
                return JSONResponse({"error": "unauthorized"}, status_code=401)

        rows = await self.admin.database.admin_read(
            lambda db: db.execute(
                "SELECT username,email,password_hash,enabled,session_version FROM admin_users"
            ).fetchall()
        )
        matched: sqlite3.Row | None = None
        for row in rows:
            same_name = hmac.compare_digest(str(row[0]).encode(), username.encode())
            if same_name:
                matched = row
        password_ok = (
            _verify_password(password, str(matched[2]))
            if matched is not None
            else _verify_unknown_password(password)
        )
        valid = matched is not None and bool(matched[3]) and valid_length and password_ok
        if not valid:
            timestamp = datetime.now(UTC).isoformat()

            def record_failure(db: sqlite3.Connection) -> None:
                if matched is not None:
                    db.execute(
                        "UPDATE admin_users SET last_failed_at=?,last_failed_source=? "
                        "WHERE username=?",
                        (timestamp, address, matched[0]),
                    )
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        timestamp,
                        "unknown",
                        "admin.login_failed",
                        address,
                        json.dumps({"username": username}, separators=(",", ":")),
                    ),
                )

            await self.admin.database.admin_write(record_failure)
            async with self._lock:
                for key in (key_user, key_address):
                    count, _deadline = self._failures.get(key, (0, 0.0))
                    count += 1
                    delay = 0.0 if count < 5 else min(900.0, float(2 ** (count - 4)))
                    self._failures[key] = (count, now + delay)
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        if matched is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        timestamp = datetime.now(UTC).isoformat()
        await self.admin.database.admin_write(
            lambda db: (
                db.execute(
                    "UPDATE admin_users SET last_login_at=?,last_login_source=? WHERE username=?",
                    (timestamp, address, matched[0]),
                ),
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        timestamp,
                        str(matched[0]),
                        "admin.login_succeeded",
                        address,
                        json.dumps({"username": str(matched[0])}, separators=(",", ":")),
                    ),
                ),
            )
        )
        async with self._lock:
            self._failures.pop(key_user, None)
            self._failures.pop(key_address, None)
            session = _Session(
                secrets.token_urlsafe(32),
                str(matched[0]),
                secrets.token_urlsafe(32),
                now,
                now,
                int(matched[4]),
            )
            self._sessions[session.session_id] = session
        response = JSONResponse({"csrf_token": session.csrf})
        self._set_cookie(response, session)
        return response

    async def _origin_ok(self, request: Request) -> bool:
        origin = request.headers.get("origin", "")
        allowed = getattr(request.app.state, "allowed_origins", ())
        return bool(origin) and (
            origin in allowed
            or any(item.endswith(":*") and origin.startswith(item[:-1]) for item in allowed)
        )

    async def _authorized(
        self, request: Request, *, mutating: bool = False
    ) -> tuple[_Session | None, Response | None]:
        session = await self.session(request)
        if session is None:
            return None, JSONResponse({"error": "unauthorized"}, status_code=401)
        if mutating:
            if not await self._origin_ok(request):
                return None, JSONResponse({"error": "unauthorized"}, status_code=401)
            header_token = request.headers.get("x-csrf-token", "")
            body = await request.body()
            body_token = ""
            if request.headers.get("content-type", "").startswith("application/json"):
                try:
                    supplied_body = json.loads(body).get("csrf_token", "")
                    if isinstance(supplied_body, str):
                        body_token = supplied_body
                except (ValueError, AttributeError):
                    pass
            elif request.headers.get("content-type", "").startswith(
                "application/x-www-form-urlencoded"
            ):
                parsed = parse_qs(body.decode("utf-8", errors="ignore"))
                body_token = parsed.get("csrf_token", [""])[0]
            if not (
                hmac.compare_digest(header_token, session.csrf)
                and hmac.compare_digest(body_token, session.csrf)
            ):
                return None, JSONResponse({"error": "unauthorized"}, status_code=401)
        return session, None

    async def root(self, request: Request) -> Response:
        session = await self.session(request)
        if session is None:
            return RedirectResponse("/login", status_code=303)
        return await self._static("index.html")

    async def login_page(self, _request: Request) -> Response:
        return await self._static("login.html")

    async def _static(self, name: str) -> Response:
        resource = files("miautrix_itflow_mcp").joinpath("static", name)
        return Response(
            resource.read_bytes(),
            media_type={".html": "text/html", ".css": "text/css", ".js": "text/javascript"}[
                name[name.rfind(".") :]
            ],
        )

    async def static(self, request: Request) -> Response:
        name = request.path_params.get("path", "")
        if name not in {"panel.css", "panel.js"}:
            return Response(status_code=404)
        return await self._static(name)

    async def logout(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        timestamp = datetime.now(UTC).isoformat()
        source = request.client.host if request.client else "unknown"
        await self.admin.database.admin_write(
            lambda db: db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (timestamp, session.username, "admin.logout", source, "{}"),
            )
        )
        async with self._lock:
            self._sessions.pop(session.session_id, None)
        return self._clear_cookie(JSONResponse({"ok": True}))

    async def logout_page(self, _request: Request) -> Response:
        return RedirectResponse("/", status_code=303)

    async def api_not_found(self, request: Request) -> Response:
        _session, error = await self._authorized(request)
        return error if error is not None else Response(status_code=404)

    async def _audit_read(self, actor: str, action: str, source: str, detail: str = "{}") -> None:
        timestamp = datetime.now(UTC).isoformat()
        await self.admin.database.admin_write(
            lambda db: db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (timestamp, actor, action, source, detail),
            )
        )

    async def users(self, request: Request) -> Response:
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        source = request.client.host if request.client else "unknown"
        await self._audit_read(session.username, "admin.users_listed", source)
        rows = await self.admin.database.admin_read(
            lambda db: db.execute(
                "SELECT username,email,enabled,last_login_at,last_login_source,last_failed_at,"
                "last_failed_source FROM admin_users ORDER BY username"
            ).fetchall()
        )
        history = await self.admin.database.admin_read(
            lambda db: db.execute(
                "SELECT action,actor,detail_json,timestamp FROM admin_audit "
                "WHERE action IN ('admin.created','admin.password_reset') "
                "ORDER BY id DESC LIMIT 1000"
            ).fetchall()
        )
        history_by_user: dict[str, dict[str, str]] = {}
        for event in history:
            try:
                name = str(json.loads(event[2])["username"])
            except (ValueError, KeyError, TypeError):
                continue
            fields = history_by_user.setdefault(name, {})
            if event[0] == "admin.created":
                fields.setdefault("created_at", str(event[3]))
                fields.setdefault("created_by", str(event[1]))
            elif event[0] == "admin.password_reset":
                fields.setdefault("last_password_reset_at", str(event[3]))
                fields.setdefault("last_password_reset_by", str(event[1]))
        now = time.monotonic()
        async with self._lock:
            for session_id, active in tuple(self._sessions.items()):
                if (
                    now - active.touched >= _IDLE_SECONDS
                    or now - active.created >= _ABSOLUTE_SECONDS
                ):
                    self._sessions.pop(session_id, None)
        enriched: list[dict[str, Any]] = []
        for row in rows:
            name = str(row[0])
            name_key = hmac.digest(self.admin.secret_key, name.casefold().encode(), "sha256").hex()
            failures, user_deadline = self._failures.get(("user", name_key), (0, 0.0))
            address_failures, address_deadline = (
                self._failures.get(("address", str(row[6])), (0, 0.0)) if row[6] else (0, 0.0)
            )
            blocked_for = max(0.0, user_deadline - now, address_deadline - now)
            enriched.append(
                {
                    "username": name,
                    "email": row[1],
                    "enabled": bool(row[2]),
                    "last_login_at": row[3],
                    "last_login_source": row[4],
                    "last_failed_at": row[5],
                    "last_failed_source": row[6],
                    "failed_attempts": max(failures, address_failures),
                    "blocked": blocked_for > 0,
                    "blocked_until": (
                        datetime.now(UTC) + timedelta(seconds=blocked_for)
                    ).isoformat()
                    if blocked_for
                    else None,
                    "failure_counter_note": "In-memory counter; resets when the process restarts.",
                    "active_sessions": sum(
                        hmac.compare_digest(session.username, name)
                        for session in self._sessions.values()
                    ),
                    **history_by_user.get(name, {}),
                }
            )
        return JSONResponse({"users": enriched})

    async def session_info(self, request: Request) -> Response:
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"csrf_token": session.csrf})

    async def delete_administrator(self, actor: str, username: str, source: str) -> None:
        """Delete under one immediate transaction with self and last-user guards."""
        if hmac.compare_digest(username, actor):
            timestamp = datetime.now(UTC).isoformat()
            await self.admin.database.admin_write(
                lambda db: db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        timestamp,
                        actor,
                        "admin.delete_rejected",
                        source,
                        json.dumps({"username": username, "reason": "self"}, separators=(",", ":")),
                    ),
                )
            )
            raise PermissionError("self")
        timestamp = datetime.now(UTC).isoformat()

        def delete_user(db: sqlite3.Connection) -> bool:
            existing = db.execute(
                "SELECT username FROM admin_users WHERE username=? AND enabled=1", (username,)
            ).fetchone()
            if existing is None:
                raise LookupError
            count = int(
                db.execute("SELECT count(*) FROM admin_users WHERE enabled=1").fetchone()[0]
            )
            if count <= 1:
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        timestamp,
                        actor,
                        "admin.delete_rejected",
                        source,
                        json.dumps(
                            {"username": username, "reason": "last_administrator"},
                            separators=(",", ":"),
                        ),
                    ),
                )
                return False
            cursor = db.execute(
                "DELETE FROM admin_users WHERE username=? AND enabled=1", (username,)
            )
            if cursor.rowcount != 1:
                raise LookupError
            db.execute(
                "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                "VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    actor,
                    "admin.deleted",
                    source,
                    json.dumps({"username": username}, separators=(",", ":")),
                ),
            )
            return True

        deleted = await self.admin.database.admin_write(delete_user)
        if not deleted:
            raise RuntimeError("last administrator")
        self.invalidate_user_sessions(username)

    async def user_action(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        username = request.path_params["username"]
        action = request.path_params.get("action", "delete")
        if request.method == "DELETE":
            body: dict[str, Any] = {}
        else:
            try:
                body = await request.json()
            except (ValueError, json.JSONDecodeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
        source = request.client.host if request.client else "unknown"
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if action == "email":
            email = body.get("email")
            if not isinstance(email, str) or len(email) > 320 or "\n" in email:
                return JSONResponse({"error": "invalid request"}, status_code=400)

            def update_email(db: sqlite3.Connection) -> None:
                cursor = db.execute(
                    "UPDATE admin_users SET email=? WHERE username=?", (email, username)
                )
                if cursor.rowcount != 1:
                    raise LookupError
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        now,
                        session.username,
                        "admin.email_changed",
                        source,
                        json.dumps({"username": username}),
                    ),
                )

            try:
                await self.admin.database.admin_write(update_email)
            except LookupError:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        elif action == "password":
            password = body.get("password")
            if not isinstance(password, str) or len(password) < _PASSWORD_BYTES:
                return JSONResponse({"error": "invalid request"}, status_code=400)
            encoded = password_hash(password)

            def reset_password(db: sqlite3.Connection) -> None:
                cursor = db.execute(
                    "UPDATE admin_users SET password_hash=?,session_version=session_version+1 "
                    "WHERE username=?",
                    (encoded, username),
                )
                if cursor.rowcount != 1:
                    raise LookupError
                db.execute(
                    "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                    "VALUES(?,?,?,?,?)",
                    (
                        now,
                        session.username,
                        "admin.password_reset",
                        source,
                        json.dumps({"username": username}),
                    ),
                )

            try:
                await self.admin.database.admin_write(reset_password)
            except LookupError:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            self.invalidate_user_sessions(username)
        elif action == "delete":
            try:
                await self.delete_administrator(session.username, username, source)
            except PermissionError:
                return JSONResponse(
                    {"error": "cannot delete current administrator"}, status_code=409
                )
            except RuntimeError:
                return JSONResponse(
                    {"error": "cannot delete the last administrator"}, status_code=409
                )
            except LookupError:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        else:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"ok": True})

    async def audit(self, request: Request) -> Response:
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "GET" and "search" in request.query_params:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        try:
            offset = max(0, int(request.query_params.get("offset", "0")))
            limit = min(100, max(1, int(request.query_params.get("limit", "50"))))
            if request.method == "POST":
                body = await request.json()
                search = body.get("search", "") if isinstance(body, dict) else None
            else:
                search = ""
            if not isinstance(search, str) or len(search) > 200:
                raise ValueError
        except ValueError:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        source = request.client.host if request.client else "unknown"
        await self._audit_read(
            session.username,
            "admin.audit_viewed",
            source,
            json.dumps({"limit": limit, "offset": offset}, separators=(",", ":")),
        )
        pattern = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        admin_columns = ("CAST(id AS TEXT)", "timestamp", "actor", "action", "source")
        operation_columns = (
            "CAST(id AS TEXT)",
            "timestamp",
            "identity",
            "tool",
            "operation_id",
            "CAST(client_id AS TEXT)",
            "CAST(project_id AS TEXT)",
            "CAST(ticket_id AS TEXT)",
            "CAST(entity_id AS TEXT)",
            "outcome",
            "error_code",
            "correlation_id",
            "CAST(duration_ms AS TEXT)",
        )
        admin_parameters = (search, *([pattern] * len(admin_columns)), limit, offset)
        operation_parameters = (search, *([pattern] * len(operation_columns)), limit, offset)
        admin_count_parameters = (search, *([pattern] * len(admin_columns)))
        operation_count_parameters = (search, *([pattern] * len(operation_columns)))
        page = await self.admin.database.admin_read(
            lambda db: {
                "admin": [
                    dict(row)
                    for row in db.execute(
                        "SELECT id,timestamp,actor,action,source,detail_json "
                        "FROM admin_audit WHERE "
                        "(? = '' OR CAST(id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR timestamp LIKE ? ESCAPE '!' OR actor LIKE ? ESCAPE '!' "
                        "OR action LIKE ? ESCAPE '!' OR source LIKE ? ESCAPE '!') "
                        "ORDER BY id DESC LIMIT ? OFFSET ?",
                        admin_parameters,
                    ).fetchall()
                ],
                "operations": [
                    dict(row)
                    for row in db.execute(
                        "SELECT id,timestamp,identity,tool,operation_id,client_id,project_id,"
                        "ticket_id,entity_id,outcome,error_code,correlation_id,duration_ms "
                        "FROM audit "
                        "WHERE (? = '' OR CAST(id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR timestamp LIKE ? ESCAPE '!' OR identity LIKE ? ESCAPE '!' "
                        "OR tool LIKE ? ESCAPE '!' OR operation_id LIKE ? ESCAPE '!' "
                        "OR CAST(client_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(project_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(ticket_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(entity_id AS TEXT) LIKE ? ESCAPE '!' OR outcome LIKE ? ESCAPE '!' "
                        "OR error_code LIKE ? ESCAPE '!' OR correlation_id LIKE ? ESCAPE '!' "
                        "OR CAST(duration_ms AS TEXT) LIKE ? ESCAPE '!') "
                        "ORDER BY id DESC LIMIT ? OFFSET ?",
                        operation_parameters,
                    ).fetchall()
                ],
                "page": {
                    "limit": limit,
                    "offset": offset,
                    "admin_total": db.execute(
                        "SELECT count(*) FROM admin_audit WHERE (? = '' OR "
                        "CAST(id AS TEXT) LIKE ? ESCAPE '!' OR timestamp LIKE ? ESCAPE '!' "
                        "OR actor LIKE ? ESCAPE '!' OR action LIKE ? ESCAPE '!' "
                        "OR source LIKE ? ESCAPE '!')",
                        admin_count_parameters,
                    ).fetchone()[0],
                    "operations_total": db.execute(
                        "SELECT count(*) FROM audit WHERE (? = '' OR "
                        "CAST(id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR timestamp LIKE ? ESCAPE '!' OR identity LIKE ? ESCAPE '!' "
                        "OR tool LIKE ? ESCAPE '!' OR operation_id LIKE ? ESCAPE '!' "
                        "OR CAST(client_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(project_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(ticket_id AS TEXT) LIKE ? ESCAPE '!' "
                        "OR CAST(entity_id AS TEXT) LIKE ? ESCAPE '!' OR outcome LIKE ? ESCAPE '!' "
                        "OR error_code LIKE ? ESCAPE '!' OR correlation_id LIKE ? ESCAPE '!' "
                        "OR CAST(duration_ms AS TEXT) LIKE ? ESCAPE '!')",
                        operation_count_parameters,
                    ).fetchone()[0],
                },
            }
        )
        return JSONResponse(page)

    async def identities(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=request.method == "POST")
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        source = request.client.host if request.client else "unknown"
        if request.method == "GET":
            # Last activity and the operation count per agent (I10), read straight from
            # the operations audit so the figure cannot drift from it: there is no
            # counter to keep in step, the audit **is** the count. Identities that never
            # called anything simply have no row, which reads as "never".
            activity = await self.admin.database.admin_read(
                lambda db: {
                    str(row[0]): (str(row[1]), int(row[2]), int(row[3]))
                    for row in db.execute(
                        "SELECT identity,max(timestamp),count(*),"
                        "sum(CASE WHEN outcome='denied' THEN 1 ELSE 0 END) "
                        "FROM audit GROUP BY identity"
                    ).fetchall()
                }
            )
            rows = await self.admin.database.admin_read(
                lambda db: [
                    dict(row)
                    for row in db.execute(
                        "SELECT name,role,client_ids_json,project_ids_json,ticket_ids_json,"
                        "enabled,agent_id,expires_at,allowed_tools_json,denied_tools_json,"
                        "allowed_credential_scopes_json "
                        "FROM identities ORDER BY name"
                    ).fetchall()
                ]
            )
            return JSONResponse(
                {
                    "identities": [
                        {
                            "name": row["name"],
                            "role": row["role"],
                            "client_ids": json.loads(row["client_ids_json"]),
                            "project_ids": json.loads(row["project_ids_json"])
                            if row["project_ids_json"]
                            else None,
                            "ticket_ids": json.loads(row["ticket_ids_json"])
                            if row["ticket_ids_json"]
                            else None,
                            "enabled": bool(row["enabled"]),
                            # The stable id is shown because it is what an operator must
                            # quote when an agent is renamed; it is an identifier, not a
                            # secret, and it unlocks nothing on its own.
                            "agent_id": row["agent_id"] or None,
                            # None means this token never expires: a decision the
                            # operator had to confirm, so the panel states it plainly
                            # instead of leaving the column blank.
                            "expires_at": row["expires_at"] or None,
                            # Shown so an operator can see at a glance which agents are
                            # narrowed. None means "whatever the role grants" (I07).
                            "allowed_tools": json.loads(row["allowed_tools_json"])
                            if row["allowed_tools_json"]
                            else None,
                            "denied_tools": json.loads(row["denied_tools_json"])
                            if row["denied_tools_json"]
                            else None,
                            "allowed_credential_scopes": json.loads(
                                row["allowed_credential_scopes_json"]
                            )
                            if row["allowed_credential_scopes_json"]
                            else None,
                            # The set the policy would actually allow, so the
                            # operator reads an answer instead of doing set arithmetic
                            # between the role, the allowlist and the denial (W09).
                            "effective_tools": _effective_tools(
                                row["role"],
                                row["allowed_tools_json"],
                                row["denied_tools_json"],
                            ),
                            "last_seen": activity.get(row["name"], (None, 0, 0))[0],
                            "operations": activity.get(row["name"], (None, 0, 0))[1],
                            # Denials are shown next to the total because an agent whose
                            # calls are mostly refused is a misconfiguration, and the
                            # panel is where somebody would notice.
                            "denied": activity.get(row["name"], (None, 0, 0))[2],
                        }
                        for row in rows
                    ]
                }
            )
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            try:
                body = await request.json()
                name, role = body["name"], body["role"]
                clients, projects, tickets = (
                    body["client_ids"],
                    body.get("project_ids"),
                    body.get("ticket_ids"),
                )
                if not isinstance(name, str) or not isinstance(role, str):
                    raise ValueError
                expires_in_days = _expiry_days(body)
                allowed_tools = _tool_list(body, "allowed_tools")
                denied_tools = _tool_list(body, "denied_tools")
                mapping = {
                    "identity": [
                        {
                            "name": name,
                            "role": role,
                            "token_sha256": "0" * 64,
                            "client_ids": clients,
                            **({} if projects is None else {"project_ids": projects}),
                            **({} if tickets is None else {"ticket_ids": tickets}),
                            **({} if allowed_tools is None else {"allowed_tools": allowed_tools}),
                            **({} if denied_tools is None else {"denied_tools": denied_tools}),
                        }
                    ]
                }
                _identities, _credentials, problems = validate_identity_mapping(mapping)
                if problems:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
            try:
                token = await self.admin.create_identity(
                    name,
                    role,
                    clients,
                    projects,
                    tickets,
                    session.username,
                    source,
                    expires_in_days=expires_in_days,
                    allowed_tools=allowed_tools,
                    denied_tools=denied_tools,
                )
            except sqlite3.IntegrityError:
                return JSONResponse({"error": "conflict"}, status_code=409)
            try:
                boot_settings = self.admin.boot_settings
                boot_environment = self.admin.boot_environment
                if boot_settings is None or boot_environment is None:
                    raise RuntimeError("Administration reload is not attached to a running server.")
                expected, expected_keys = await self.admin.runtime_generation(
                    boot_settings, boot_environment
                )
                await self.admin.reload()
            except (ConfigError, RuntimeError, ssl.SSLError, OSError, httpx.InvalidURL):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            snapshot = self.admin.snapshot
            if snapshot is None or not self._runtime_matches(snapshot, expected, expected_keys):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            return JSONResponse({"name": name, "token": token}, status_code=201)

    async def identity_action(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            source = request.client.host if request.client else "unknown"
            changed = await self.admin.revoke_identity(
                request.path_params["name"], session.username, source
            )
            if not changed:
                return JSONResponse({"error": "not found"}, status_code=404)
            return await self._reload_or_503({"ok": True})

    async def identity_reinstate(self, request: Request) -> Response:
        """Bring a revoked identity back (I05), keeping its stable agent id."""
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            source = request.client.host if request.client else "unknown"
            changed = await self.admin.reinstate_identity(
                request.path_params["name"], session.username, source
            )
            if not changed:
                return JSONResponse({"error": "not found"}, status_code=404)
            return await self._reload_or_503({"ok": True})

    async def identity_token(self, request: Request) -> Response:
        """Issue a new bearer token for an identity (I04).

        The token is in the response once and nowhere else: not in the audit, not in a
        later read of the identity, and not in a log. The same rule as enrolment (G07).
        """
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            source = request.client.host if request.client else "unknown"
            try:
                body = await request.json()
            except (ValueError, TypeError):
                body = {}
            try:
                expires_in_days = _expiry_days(body if isinstance(body, dict) else {})
            except ValueError:
                return JSONResponse({"error": "invalid request"}, status_code=400)
            token = await self.admin.rotate_identity_token(
                request.path_params["name"],
                session.username,
                source,
                expires_in_days=expires_in_days,
            )
            if token is None:
                return JSONResponse({"error": "not found"}, status_code=404)
            # The reload is what retires the old token. If it does not land, say so
            # rather than hand over a token that is not live yet.
            return await self._reload_or_503({"ok": True, "token": token})

    async def identity_update(self, request: Request) -> Response:
        """Change an existing identity's role, scopes and tool lists (I07, step 6).

        Changing a scope used to mean revoking the agent and enrolling it again, which
        destroyed its stable ``agent_id`` and with it the thread of its history, for the
        sake of a typo in a project list.

        The body is validated by the same ``validate_identity_mapping`` the file loader
        uses, with a placeholder token hash, so the panel cannot accept a shape the
        loader would later refuse and leave the service unable to start.
        """
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        name = request.path_params["name"]
        async with self._configuration_lock:
            try:
                body = await request.json()
                role = body["role"]
                clients = body["client_ids"]
                projects, tickets = body.get("project_ids"), body.get("ticket_ids")
                if not isinstance(role, str):
                    raise ValueError
                allowed_tools = _tool_list(body, "allowed_tools")
                denied_tools = _tool_list(body, "denied_tools")
                mapping = {
                    "identity": [
                        {
                            "name": name,
                            "role": role,
                            "token_sha256": "0" * 64,
                            "client_ids": clients,
                            **({} if projects is None else {"project_ids": projects}),
                            **({} if tickets is None else {"ticket_ids": tickets}),
                            **({} if allowed_tools is None else {"allowed_tools": allowed_tools}),
                            **({} if denied_tools is None else {"denied_tools": denied_tools}),
                        }
                    ]
                }
                _identities, _credentials, problems = validate_identity_mapping(mapping)
                if problems:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
            source = request.client.host if request.client else "unknown"
            changed = await self.admin.update_identity(
                name,
                role=role,
                client_ids=clients,
                project_ids=projects,
                ticket_ids=tickets,
                allowed_tools=allowed_tools,
                denied_tools=denied_tools,
                allowed_credential_scopes=None,
                actor=session.username,
                source=source,
            )
            if not changed:
                return JSONResponse({"error": "not found"}, status_code=404)
            return await self._reload_or_503({"ok": True, "name": name})

    async def identity_connection_test(self, request: Request) -> Response:
        """Check that a named identity can still reach ITFlow (I11).

        What it answers is narrow on purpose: whether the credential this identity uses
        is accepted by ITFlow right now. It never returns the key, its length, or any
        text ITFlow sent back -- D-41 keeps ITFlow content out of the panel, and an error
        body is ITFlow content. The answer is one word from a fixed vocabulary plus the
        HTTP status, which is the server's own and names no client.
        """
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        name = request.path_params["name"]
        snapshot = self.admin.snapshot
        if snapshot is None:
            return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
        known = {identity.name for identity in snapshot.current().identities}
        if name not in known:
            # Revoked and never-existed look the same from here, which is deliberate.
            return JSONResponse({"error": "not found"}, status_code=404)
        # A SettingsSnapshot has no clients: only a running runtime can be tested, and
        # saying so beats pretending the test ran.
        api = snapshot.api_for_identity(name) if isinstance(snapshot, RuntimeSnapshot) else None
        if api is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        source = request.client.host if request.client else "unknown"
        started = time.monotonic()
        verdict = "ok"
        status_code: int | None = None
        try:
            # One cheap read, with a page size of one. Clients is the smallest endpoint
            # every identity is allowed to call, so the test does not depend on scope.
            await api.read(ReadEndpoint.CLIENTS, {"limit": 1})
        except AppError as exc:
            verdict = "unauthorized" if exc.code is ErrorCode.UNAUTHENTICATED else "error"
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            verdict = "unauthorized" if status_code in {401, 403} else "error"
        except (httpx.HTTPError, ssl.SSLError, OSError):
            verdict = "unreachable"
        elapsed = int((time.monotonic() - started) * 1000)
        await self._audit_read(
            session.username,
            "identity.connection_tested",
            source,
            json.dumps(
                {"name": name, "verdict": verdict, "duration_ms": elapsed},
                separators=(",", ":"),
            ),
        )
        return JSONResponse(
            {
                "name": name,
                "verdict": verdict,
                **({} if status_code is None else {"status": status_code}),
                "duration_ms": elapsed,
            }
        )

    # The gaps are stated here, as a table, because an operator who finds a missing
    # capability in the panel should learn in the same place whether it is missing
    # because ITFlow has no endpoint for it or because this server chose not to expose
    # one. Both are permanent-until-changed facts about the API, not probe results, so
    # probing them would only invent an answer (W05, W10).
    _KNOWN_API_GAPS: tuple[dict[str, str], ...] = (
        {
            "capability": "project phases",
            "state": "absent from the ITFlow API",
            "detail": (
                "ITFlow publishes no phase endpoint anywhere in api/v1. Phases are read "
                "inside projects/read.php and assigned through a ticket field. Creating, "
                "renaming or deleting a phase is done in the ITFlow UI."
            ),
        },
        {
            "capability": "complete or reopen a project",
            "state": "exists in ITFlow, deliberately not exposed",
            "detail": (
                "projects/complete.php and projects/reopen.php exist. Completion stays "
                "with the owner (D-62, D-67), so no tool reaches them."
            ),
        },
        {
            "capability": "delete a project",
            "state": "exists in ITFlow, never exposed",
            "detail": "projects/delete.php exists. No tool here may delete anything.",
        },
        {
            "capability": "credential secrets",
            "state": "needs a decryption password",
            "detail": (
                "Credential reads and writes stay hidden until the server is configured "
                "with ITFlow's decryption password; this is why an identity can publish "
                "fewer tools than its role grants."
            ),
        },
    )

    async def capabilities(self, request: Request) -> Response:
        """Report which ITFlow reads answer for one identity, and the known gaps (W10).

        This is the panel's version of the health probe: endpoint names and one word of
        state each, never a row, a count or any text ITFlow sent back (D-41). It is run
        against a named identity because reachability is a property of that identity's
        credential, not of the server.

        It is a POST, like the per-identity connection test, because it reaches out to
        ITFlow and records that it did. A GET would be cheaper to trigger from elsewhere,
        and the CSRF check only applies to a request that carries a body.
        """
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        name = body.get("identity") if isinstance(body, dict) else None
        if not isinstance(name, str) or not name:
            return JSONResponse({"error": "identity is required"}, status_code=400)
        snapshot = self.admin.snapshot
        if snapshot is None:
            return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
        known = {identity.name for identity in snapshot.current().identities}
        if name not in known:
            # Revoked and never-existed look the same from here, as everywhere else.
            return JSONResponse({"error": "not found"}, status_code=404)
        api = snapshot.api_for_identity(name) if isinstance(snapshot, RuntimeSnapshot) else None
        if api is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        source = request.client.host if request.client else "unknown"
        started = time.monotonic()
        endpoints: dict[str, str] = {}
        for endpoint in ReadEndpoint:
            if endpoint is ReadEndpoint.CREDENTIALS:
                # Probing it would report "denied" for every server that simply has no
                # decryption password, which is a configuration choice, not a fault. The
                # gap table says so instead.
                continue
            params: dict[str, int | str] = {"limit": 1}
            if endpoint is ReadEndpoint.TASKS:
                params = {"task_id": 1}
            elif endpoint is ReadEndpoint.TICKET_REPLIES:
                params = {"ticket_id": 1, "limit": 1}
            try:
                await api.read(endpoint, params)
                endpoints[endpoint.value] = "available"
            except AppError as exc:
                if exc.code is ErrorCode.UNSUPPORTED:
                    endpoints[endpoint.value] = "missing"
                elif exc.code in {ErrorCode.UPSTREAM_DENIED, ErrorCode.UNAUTHENTICATED}:
                    endpoints[endpoint.value] = "denied"
                else:
                    endpoints[endpoint.value] = "unavailable"
            except (httpx.HTTPError, ssl.SSLError, OSError):
                endpoints[endpoint.value] = "unreachable"
        elapsed = int((time.monotonic() - started) * 1000)
        await self._audit_read(
            session.username,
            "capabilities.read",
            source,
            json.dumps(
                {"name": name, "available": sum(1 for v in endpoints.values() if v == "available")},
                separators=(",", ":"),
            ),
        )
        return JSONResponse(
            {
                "identity": name,
                "read_endpoints": endpoints,
                "known_gaps": list(self._KNOWN_API_GAPS),
                "duration_ms": elapsed,
            }
        )

    async def coordination(self, request: Request) -> Response:
        """Who is holding what, and which operations have not finished (1.11).

        One read for the two things an operator asks when agents are running: the live
        work claims, and the operations still pending or waiting to be reconciled. Both
        come from this server's own store, so the panel answers without touching ITFlow.

        A GET, unlike the capability probe: nothing is sent anywhere and nothing changes.
        Expired claims are included and marked, because an operator wants to see what an
        agent walked away from; the tools themselves hide them, since an expired claim
        holds nothing.

        What is deliberately not here: the intent text of a claim is included (an agent
        wrote it for exactly this reader), but no operation payload, result or ITFlow text
        of any kind (D-41).
        """
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        source = request.client.host if request.client else "unknown"
        now = datetime.now(UTC).isoformat()
        claims = await self.admin.database.work_claims(include_expired=True)
        operations = await self.admin.database.open_operations()
        await self._audit_read(
            session.username,
            "coordination.read",
            source,
            json.dumps(
                {"claims": len(claims), "operations": len(operations)}, separators=(",", ":")
            ),
        )
        return JSONResponse(
            {
                "claims": [
                    {
                        "ticket_id": int(row["ticket_id"]),
                        "identity": row["identity"],
                        "agent_id": row["agent_id"] or None,
                        "client_id": int(row["client_id"]),
                        "project_id": row["project_id"],
                        "claimed_at": row["claimed_at"],
                        "expires_at": row["expires_at"],
                        "expired": str(row["expires_at"]) <= now,
                        "intent": row["intent"] or None,
                        "handed_over_from": row["handed_over_from"],
                    }
                    for row in claims
                ],
                "operations": [
                    {
                        "identity": row["identity"],
                        "operation_id": row["operation_id"],
                        "tool": row["tool"],
                        "status": row["status"],
                        "created_at": row["created_at"],
                        "updated_at": row["updated_at"],
                        "client_id": row["client_id"],
                        "project_id": row["project_id"],
                        "ticket_id": row["ticket_id"],
                    }
                    for row in operations
                ],
            }
        )

    async def metrics(self, request: Request) -> Response:
        """Operational metrics for a window, derived from the audit table (1.12).

        A GET: nothing is sent anywhere and nothing changes. Everything here is a question
        asked of the audit rows the server already wrote, so a number on this screen and a
        row in the audit grid cannot disagree. That is the whole design -- see
        ``Database.metrics`` for why a counter was rejected.

        Like the coordination view, it touches only the local store, so it answers with
        ITFlow down, which is when an operator looks.
        """
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            window_hours = int(request.query_params.get("window_hours", "24"))
        except ValueError:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        if not 1 <= window_hours <= 24 * 400:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        source = request.client.host if request.client else "unknown"
        data = await self.admin.database.metrics(window_hours=window_hours)
        await self._audit_read(
            session.username,
            "metrics.read",
            source,
            json.dumps({"window_hours": window_hours}, separators=(",", ":")),
        )
        return JSONResponse(data)

    async def audit_export(self, request: Request) -> Response:
        """Download the audit as CSV or JSON lines, with the grid's own columns (1.12).

        The panel could already show and page the audit; what it could not do was hand it
        to anyone. An export is how an audit survives this server: a retention sweep at
        400 days is not a disaster if somebody took a copy.

        Two decisions worth stating. First, **the export carries exactly the columns the
        grid shows** -- identifiers, outcome, error code, duration. Not ``detail_json``
        from the admin table, which is free text an administrator wrote and the one place
        a careless hand could have put a value worth protecting; the grid shows it on
        screen, to a logged-in administrator, which is a narrower audience than a file
        that gets mailed around. Second, **the export is itself audited**, with the row
        count, because taking a copy of the audit is exactly the kind of act the audit
        exists to record.

        A GET with a bounded ``limit``: nothing is sent anywhere, and the response is
        built in memory, so the cap is real rather than advisory.
        """
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        fmt = request.query_params.get("format", "csv").lower()
        if fmt not in {"csv", "jsonl"}:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        try:
            limit = int(request.query_params.get("limit", "5000"))
        except ValueError:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        if not 1 <= limit <= 50000:
            return JSONResponse({"error": "invalid request"}, status_code=400)
        columns = (
            "id",
            "timestamp",
            "identity",
            "agent_id",
            "tool",
            "operation_id",
            "client_id",
            "project_id",
            "ticket_id",
            "entity_id",
            "outcome",
            "error_code",
            "correlation_id",
            "duration_ms",
        )
        rows = await self.admin.database.admin_read(
            lambda db: [
                dict(row)
                for row in db.execute(
                    f"SELECT {','.join(columns)} FROM audit ORDER BY id DESC LIMIT ?",  # noqa: S608
                    (limit,),
                ).fetchall()
            ]
        )
        source = request.client.host if request.client else "unknown"
        await self._audit_read(
            session.username,
            "audit.exported",
            source,
            json.dumps({"format": fmt, "rows": len(rows)}, separators=(",", ":")),
        )
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        if fmt == "jsonl":
            body = "".join(
                json.dumps(row, separators=(",", ":"), sort_keys=True, default=str) + "\n"
                for row in rows
            )
            media_type = "application/x-ndjson"
            suffix = "jsonl"
        else:
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            body = buffer.getvalue()
            media_type = "text/csv; charset=utf-8"
            suffix = "csv"
        return Response(
            body,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="mcp-audit-{stamp}.{suffix}"',
                "Cache-Control": "no-store",
            },
        )

    async def diagnostics(self, request: Request) -> Response:
        """A diagnostic bundle with no secrets in it (1.12).

        This exists so somebody who is not the owner can diagnose this server without
        being sent screenshots. That is only safe if the bundle cannot carry a secret, so
        it is built as an **explicit projection**: every field is named here, and a
        setting that holds a secret is reported as ``configured: true|false`` and never as
        a value, a length or a prefix (D-41, and the ERR-048 rule).

        It is deliberately **not** a projection of ``Settings`` by iteration. Walking the
        dataclass would mean that the next field anybody adds appears in the bundle by
        default, and the next field might be a secret. Naming the fields means a new one
        is absent until someone decides it belongs.

        It reads nothing from ITFlow, so it answers when ITFlow is down -- which is a
        large share of the cases where a bundle is wanted at all.
        """
        session, error = await self._authorized(request)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        snapshot = self.admin.snapshot
        settings = snapshot.current() if snapshot is not None else None
        source = request.client.host if request.client else "unknown"
        schema = await self.admin.database.admin_read(
            lambda db: {
                "user_version": int(db.execute("PRAGMA user_version").fetchone()[0]),
                "tables": sorted(
                    str(row[0])
                    for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name NOT LIKE 'sqlite_%'"
                    ).fetchall()
                ),
                "audit_rows": int(db.execute("SELECT count(*) FROM audit").fetchone()[0]),
                "admin_audit_rows": int(
                    db.execute("SELECT count(*) FROM admin_audit").fetchone()[0]
                ),
                "operations_rows": int(db.execute("SELECT count(*) FROM operations").fetchone()[0]),
                "oldest_audit_at": db.execute("SELECT min(timestamp) FROM audit").fetchone()[0],
                "newest_audit_at": db.execute("SELECT max(timestamp) FROM audit").fetchone()[0],
            }
        )
        bundle = diagnostic_bundle(
            settings,
            schema,
            log_format=resolve_log_format(os.environ.get("MCP_LOG_FORMAT")),
            version=__version__,
        )
        await self._audit_read(
            session.username,
            "diagnostics.read",
            source,
            json.dumps({"identities": len(bundle["identities"])}, separators=(",", ":")),
        )
        if request.query_params.get("download") == "1":
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            return Response(
                json.dumps(bundle, indent=2, sort_keys=True, default=str),
                media_type="application/json",
                headers={
                    "Content-Disposition": f'attachment; filename="mcp-diagnostics-{stamp}.json"',
                    "Cache-Control": "no-store",
                },
            )
        return JSONResponse(bundle)

    async def _reload_or_503(self, payload: dict[str, object]) -> Response:
        """Reload the runtime and prove the generation that is live is the saved one.

        Shared by every route that changes an identity, so none of them can drift into
        reporting success on a change the running process never picked up.
        """
        try:
            boot_settings = self.admin.boot_settings
            boot_environment = self.admin.boot_environment
            if boot_settings is None or boot_environment is None:
                raise RuntimeError("Administration reload is not attached to a running server.")
            expected, expected_keys = await self.admin.runtime_generation(
                boot_settings, boot_environment
            )
            await self.admin.reload()
        except (ConfigError, RuntimeError, ssl.SSLError, OSError, httpx.InvalidURL):
            return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
        snapshot = self.admin.snapshot
        if snapshot is None or not self._runtime_matches(snapshot, expected, expected_keys):
            return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
        return JSONResponse(payload)

    async def identity_api_key(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=True)
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            try:
                body = await request.json()
                value = body.get("api_key")
                if value is not None and not isinstance(value, str):
                    raise ValueError
            except (ValueError, json.JSONDecodeError, AttributeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
            name = request.path_params["name"]
            exists = await self.admin.database.admin_read(
                lambda db: db.execute(
                    "SELECT 1 FROM identities WHERE name=? AND enabled=1", (name,)
                ).fetchone()
            )
            if exists is None:
                return JSONResponse({"error": "not found"}, status_code=404)
            source = request.client.host if request.client else "unknown"
            timestamp = datetime.now(UTC).isoformat()
            if value is None:
                await self.admin.database.admin_write(
                    lambda db: (
                        db.execute(
                            "DELETE FROM mcp_secrets WHERE key=?",
                            (f"identity:{name}:itflow_api_key",),
                        ),
                        db.execute(
                            "INSERT INTO admin_audit(timestamp,actor,action,source,detail_json) "
                            "VALUES(?,?,?,?,?)",
                            (
                                timestamp,
                                session.username,
                                "identity.api_key_reset",
                                source,
                                json.dumps({"name": name}, separators=(",", ":")),
                            ),
                        ),
                    )
                )
            else:
                await self.admin.store_identity_api_key(
                    name, value, actor=session.username, source=source
                )
            try:
                boot_settings = self.admin.boot_settings
                boot_environment = self.admin.boot_environment
                if boot_settings is None or boot_environment is None:
                    raise RuntimeError("Administration reload is not attached to a running server.")
                expected, expected_keys = await self.admin.runtime_generation(
                    boot_settings, boot_environment
                )
                await self.admin.reload()
            except (ConfigError, RuntimeError, ssl.SSLError, OSError, httpx.InvalidURL):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            snapshot = self.admin.snapshot
            if snapshot is None or not self._runtime_matches(snapshot, expected, expected_keys):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            return JSONResponse({"ok": True})

    @staticmethod
    def _settings_match(actual: Any, expected: Any) -> bool:
        from dataclasses import fields

        return all(
            (
                hmac.compare_digest(
                    actual.itflow_api_key.reveal(), expected.itflow_api_key.reveal()
                )
                if item.name == "itflow_api_key"
                else getattr(actual, item.name) == getattr(expected, item.name)
            )
            for item in fields(expected)
        )

    @classmethod
    def _runtime_matches(cls, snapshot: Any, expected: Any, expected_keys: dict[str, str]) -> bool:
        published_match = getattr(snapshot, "published_generation_matches", None)
        if callable(published_match):
            return bool(published_match(expected, expected_keys))
        compare_keys = getattr(snapshot, "identity_api_keys_match", None)
        return (
            cls._settings_match(snapshot.current(), expected)
            and callable(compare_keys)
            and compare_keys(expected_keys)
        )

    async def settings(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=request.method == "PATCH")
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "GET":
            values = await self.admin.load_settings_mapping()
            visible: dict[str, object] = {
                key: values[key]
                for key in (
                    "read_only",
                    "allowed_client_ids",
                    "allowed_project_ids",
                    "allowed_sources",
                    "itflow_base_url",
                    "itflow_host_header",
                )
                if key in values
            }
            boot = self.admin.boot_settings
            if boot is not None:
                visible["ceilings"] = {
                    "read_only": boot.read_only,
                    "allowed_client_ids": sorted(boot.allowed_client_ids),
                    "allowed_project_ids": (
                        None
                        if boot.allowed_project_ids is None
                        else sorted(boot.allowed_project_ids)
                    ),
                    "allowed_sources": [str(item) for item in boot.allowed_sources],
                }
            return JSONResponse({"settings": visible})
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            try:
                proposal = await request.json()
                if not isinstance(proposal, dict):
                    raise ValueError
                proposal.pop("csrf_token", None)
                values, api_key, expected = await self.admin.validate_settings_proposal(proposal)
            except (ValueError, json.JSONDecodeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
            except ConfigError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            source = request.client.host if request.client else "unknown"
            await self.admin.save_settings_proposal(values, api_key, session.username, source)
            try:
                boot_settings = self.admin.boot_settings
                boot_environment = self.admin.boot_environment
                if boot_settings is None or boot_environment is None:
                    raise RuntimeError("Administration reload is not attached to a running server.")
                expected, expected_keys = await self.admin.runtime_generation(
                    boot_settings, boot_environment
                )
                await self.admin.reload()
            except (ConfigError, RuntimeError, ssl.SSLError, OSError, httpx.InvalidURL):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            snapshot = self.admin.snapshot
            if snapshot is None:
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            if not self._runtime_matches(snapshot, expected, expected_keys):
                return JSONResponse({"error": "hay cambios guardados sin cargar"}, status_code=503)
            return JSONResponse({"ok": True})

    async def public_replies(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=request.method == "PATCH")
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "GET":
            configuration = await self.admin.load_public_reply_configuration()
            return JSONResponse({"public_replies": configuration})
        if self._configuration_lock.locked():
            return JSONResponse({"error": "conflict"}, status_code=409)
        async with self._configuration_lock:
            try:
                proposal = await request.json()
                if not isinstance(proposal, dict):
                    raise ValueError
                proposal.pop("csrf_token", None)
                await self.admin.save_public_reply_configuration(
                    proposal,
                    session.username,
                    request.client.host if request.client else "unknown",
                )
            except (ValueError, json.JSONDecodeError):
                return JSONResponse({"error": "invalid request"}, status_code=400)
            except ConfigError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            return JSONResponse({"ok": True})

    async def credential_metadata_requests(self, request: Request) -> Response:
        session, error = await self._authorized(request, mutating=request.method != "GET")
        if error:
            return error
        if session is None:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "GET":
            return JSONResponse({"requests": await self.admin.credential_metadata_requests()})
        try:
            body = await request.json()
            decision = body.get("decision")
            if decision not in {"grant", "deny"}:
                raise ValueError
            request_id = int(request.path_params["request_id"])
            if request_id < 1:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            return JSONResponse({"error": "invalid request"}, status_code=400)
        source = request.client.host if request.client else "unknown"
        if decision == "grant":
            # No metadata call is permitted while the decrypt gate is off. Refuse without
            # trusting the requested ID or writing any grant; the request stays pending.
            recorded = await self.admin.refuse_credential_metadata_grant(
                request_id, actor=session.username, source=source
            )
            if not recorded:
                return JSONResponse({"error": "not found"}, status_code=404)
            return JSONResponse(
                {
                    "error": "trusted credential ownership metadata is unavailable; "
                    "request remains pending"
                },
                status_code=409,
            )
        changed = await self.admin.decide_credential_metadata_request(
            request_id, approve=False, actor=session.username, source=source
        )
        return JSONResponse(
            {"ok": True} if changed else {"error": "not found"}, status_code=200 if changed else 404
        )

    def routes(self) -> list[Route]:
        return [
            Route("/", self.root, methods=["GET"]),
            Route("/login", self.login_page, methods=["GET"]),
            Route("/login", self.login, methods=["POST"]),
            Route("/logout", self.logout, methods=["POST"]),
            Route("/logout", self.logout_page, methods=["GET"]),
            Route("/api", self.api_not_found, methods=["GET", "POST", "PATCH", "DELETE"]),
            Route("/api/users", self.users, methods=["GET"]),
            Route("/api/identities", self.identities, methods=["GET", "POST"]),
            Route("/api/identities/{name:str}/revoke", self.identity_action, methods=["POST"]),
            Route(
                "/api/identities/{name:str}/reinstate",
                self.identity_reinstate,
                methods=["POST"],
            ),
            Route("/api/identities/{name:str}/token", self.identity_token, methods=["POST"]),
            Route(
                "/api/identities/{name:str}/test",
                self.identity_connection_test,
                methods=["POST"],
            ),
            Route("/api/identities/{name:str}/api-key", self.identity_api_key, methods=["PATCH"]),
            Route("/api/identities/{name:str}", self.identity_update, methods=["PATCH"]),
            Route("/api/settings", self.settings, methods=["GET", "PATCH"]),
            Route("/api/public-replies", self.public_replies, methods=["GET", "PATCH"]),
            Route(
                "/api/credential-metadata-requests",
                self.credential_metadata_requests,
                methods=["GET"],
            ),
            Route(
                "/api/credential-metadata-requests/{request_id:int}",
                self.credential_metadata_requests,
                methods=["POST"],
            ),
            Route("/api/session", self.session_info, methods=["GET"]),
            Route("/api/users/{username:str}", self.user_action, methods=["DELETE"]),
            Route(
                "/api/users/{username:str}/{action:str}",
                self.user_action,
                methods=["POST", "PATCH", "DELETE"],
            ),
            Route("/api/audit", self.audit, methods=["GET", "POST"]),
            Route("/api/capabilities", self.capabilities, methods=["POST"]),
            Route("/api/coordination", self.coordination, methods=["GET"]),
            Route("/api/metrics", self.metrics, methods=["GET"]),
            Route("/api/audit/export", self.audit_export, methods=["GET"]),
            Route("/api/diagnostics", self.diagnostics, methods=["GET"]),
            Route(
                "/api/{path:path}", self.api_not_found, methods=["GET", "POST", "PATCH", "DELETE"]
            ),
            Route("/static/{path:path}", self.static, methods=["GET"]),
        ]
