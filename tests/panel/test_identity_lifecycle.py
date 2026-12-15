"""I04 and I05: rotate an agent's token, and bring a revoked identity back.

Until 1.7 both were impossible. Revocation only ever wrote ``enabled=0``, and the only
rotation on offer replaced the per-identity **ITFlow API key**, which is a different
secret from the agent's bearer token. Replacing a bearer meant enrolling again under a
new name and losing the agent's audit history to a routine credential rotation.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette

from miautrix_itflow_mcp.config import load_settings
from miautrix_itflow_mcp.panel import Panel, password_hash
from miautrix_itflow_mcp.runtime import RuntimeSnapshot
from miautrix_itflow_mcp.server import StaticTokenVerifier, _RequestGenerationMiddleware
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

KEY = b"0123456789abcdef0123456789abcdef"
KEY_B64 = base64.b64encode(KEY).decode()
PASSWORD = "FAKE-lifecycle-panel-password-ok"
ORIGIN = "https://panel.example.test"
SEED_TOKEN = "FAKE-lifecycle-seed-reader-token"

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def _panel(tmp_path: Path) -> AsyncIterator[tuple[AdminStorage, httpx.AsyncClient]]:
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='seed'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(SEED_TOKEN.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_HOST_HEADER": "itflow.example.invalid",
        "ITFLOW_API_KEY": "FAKE-lifecycle-process-api-key",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "seed",
        "MCP_ALLOWED_CLIENT_IDS": "0,1",
        "MCP_ALLOWED_SOURCES": "10.20.0.0/16",
        "MCP_DB_PATH": str(tmp_path / "lifecycle.sqlite3"),
        "MCP_TRANSPORT": "http",
        "MCP_READ_ONLY": "false",
    }
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    runtime: RuntimeSnapshot | None = None
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        await admin.create_admin("alpha", "alpha@example.test", password_hash(PASSWORD))
        runtime = RuntimeSnapshot(settings)
        admin.snapshot = runtime
        admin.boot_settings = settings
        admin.boot_environment = environment
        await admin.reload()
        panel_app = Starlette(routes=Panel(admin).routes())
        panel_app.state.allowed_origins = (ORIGIN,)
        app = _RequestGenerationMiddleware(panel_app, runtime)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            yield admin, client
    finally:
        if runtime is not None:
            await runtime.close()
        await database.close()


async def _login(client: httpx.AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/login",
        data={"username": "alpha", "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


async def _create(client: httpx.AsyncClient, headers: dict[str, str], name: str) -> str:
    response = await client.post(
        "/api/identities",
        json={
            "name": name,
            "role": "reader",
            "client_ids": [0],
            "csrf_token": headers["X-CSRF-Token"],
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


async def _identity(client: httpx.AsyncClient, headers: dict[str, str], name: str) -> Any:
    response = await client.get("/api/identities", headers=headers)
    assert response.status_code == 200
    found = [item for item in response.json()["identities"] if item["name"] == name]
    assert found, name
    return found[0]


async def test_rotating_a_token_keeps_the_identity_and_retires_the_old_token(
    tmp_path: Path,
) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        first = await _create(client, headers, "rotator")
        verifier = StaticTokenVerifier(admin.snapshot)
        async with admin.snapshot.pin():
            assert await verifier.verify_token(first) is not None
        before = await _identity(client, headers, "rotator")

        response = await client.post(
            "/api/identities/rotator/token",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        second = str(response.json()["token"])
        assert second != first

        async with admin.snapshot.pin():
            assert await verifier.verify_token(second) is not None
            assert await verifier.verify_token(first) is None

        after = await _identity(client, headers, "rotator")
        # Everything that identifies the agent survives the rotation. That is the point.
        assert after["agent_id"] == before["agent_id"]
        assert after["name"] == before["name"]
        assert after["role"] == before["role"]
        assert after["client_ids"] == before["client_ids"]
        assert after["enabled"] is True

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT token_sha256 FROM identities WHERE name='rotator'"
            ).fetchone()[0]
        )
        from miautrix_itflow_mcp.config import hash_token

        assert stored == hash_token(second)
        assert stored != hash_token(first), "the old token still authenticates"


async def test_rotation_reload_mismatch_withholds_new_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "pending-rotation")
        minted: list[str] = []
        rotate_token = admin.rotate_identity_token

        async def capture_token(*args: Any, **kwargs: Any) -> str | None:
            token = await rotate_token(*args, **kwargs)
            if token is not None:
                minted.append(token)
            return token

        admin.rotate_identity_token = capture_token  # type: ignore[method-assign]

        async def no_reload() -> int:
            return admin.snapshot.active_generation_number()

        admin.reload = no_reload  # type: ignore[method-assign]
        response = await client.post(
            "/api/identities/pending-rotation/token",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 503
        assert len(minted) == 1
        token = minted[0]
        assert "token" not in response.json()
        assert token not in response.text
        audit = await admin.database.admin_read(
            lambda db: [row[0] for row in db.execute("SELECT detail_json FROM admin_audit")]
        )
        assert token not in json.dumps(audit)
        assert token not in caplog.text


async def test_rotating_one_token_leaves_every_other_identity_alone(tmp_path: Path) -> None:
    """I03: a rotation is not a reset. The other nine agents must not notice."""
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        tokens = {
            name: await _create(client, headers, name) for name in [f"a{i}" for i in range(10)]
        }

        response = await client.post(
            "/api/identities/a4/token",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200

        from miautrix_itflow_mcp.config import hash_token

        stored = await admin.database.admin_read(
            lambda db: dict(db.execute("SELECT name,token_sha256 FROM identities").fetchall())
        )
        for name, token in tokens.items():
            if name == "a4":
                assert stored[name] != hash_token(token)
            else:
                assert stored[name] == hash_token(token), f"{name} was disturbed by a4's rotation"


async def test_the_rotated_token_is_never_written_to_the_audit(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "quiet")
        response = await client.post(
            "/api/identities/quiet/token",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        token = str(response.json()["token"])

        rows = await admin.database.admin_read(
            lambda db: [
                f"{row[0]} {row[1]}"
                for row in db.execute("SELECT action,detail_json FROM admin_audit")
            ]
        )
        joined = " ".join(rows)
        assert "identity.token_rotated" in joined
        assert token not in joined
        # The length check looks for a two-digit number, so it cannot be run over the
        # whole audit text: since 1.7 the detail carries the 32-hex agent id and, after
        # the expiry work, an ISO timestamp, and either contains any given pair by chance
        # (the timestamp does whenever the clock's seconds match). Both are machine-made
        # from their own sources and cannot encode a token's length. So the check is run
        # on what is left after dropping them, and it is made stronger instead of weaker:
        # the detail's keys must be exactly the expected set, which is what actually rules
        # out a field carrying anything token-derived.
        detail = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT detail_json FROM admin_audit WHERE action='identity.token_rotated'"
            ).fetchone()[0]
        )
        recorded = json.loads(detail)
        assert set(recorded) == {"name", "agent_id", "expires_at"}
        assert len(recorded["agent_id"]) == 32
        remainder = json.dumps(
            {key: value for key, value in recorded.items() if key not in {"agent_id", "expires_at"}}
        )
        assert str(len(token)) not in remainder
        # And a later read of the identity must not hand it back either.
        listing = await client.get("/api/identities", headers=headers)
        assert token not in listing.text


async def test_a_revoked_identity_can_be_brought_back_with_the_same_agent_id(
    tmp_path: Path,
) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "returner")
        original = await _identity(client, headers, "returner")

        revoked = await client.post(
            "/api/identities/returner/revoke",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert revoked.status_code == 200
        assert (await _identity(client, headers, "returner"))["enabled"] is False

        back = await client.post(
            "/api/identities/returner/reinstate",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert back.status_code == 200, back.text
        restored = await _identity(client, headers, "returner")
        assert restored["enabled"] is True
        assert restored["agent_id"] == original["agent_id"], "it came back as a lookalike"

        actions = await admin.database.admin_read(
            lambda db: [
                row[0]
                for row in db.execute(
                    "SELECT action FROM admin_audit WHERE action LIKE 'identity.%' ORDER BY rowid"
                )
            ]
        )
        assert actions == ["identity.created", "identity.revoked", "identity.reinstated"]


async def test_reinstating_an_identity_that_is_not_revoked_is_a_404(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "already-on")
        response = await client.post(
            "/api/identities/already-on/reinstate",
            json={"csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 404


async def test_the_new_routes_refuse_an_unauthenticated_caller(tmp_path: Path) -> None:
    """G02: a new route is a new door, and it has to be locked like the rest."""
    async with _panel(tmp_path) as (_admin, client):
        for path in ("/api/identities/x/token", "/api/identities/x/reinstate"):
            response = await client.post(path, json={}, headers={"Origin": ORIGIN})
            assert response.status_code == 401, path


async def test_the_new_routes_refuse_a_session_without_its_csrf_token(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        for path in ("/api/identities/x/token", "/api/identities/x/reinstate"):
            response = await client.post(path, json={}, headers={"Origin": ORIGIN})
            assert response.status_code in {401, 403}, path
        assert headers["X-CSRF-Token"]
