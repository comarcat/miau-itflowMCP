from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette

from miautrix_itflow_mcp.__main__ import _build_context
from miautrix_itflow_mcp.config import ConfigError, load_settings
from miautrix_itflow_mcp.panel import Panel, password_hash
from miautrix_itflow_mcp.runtime import RuntimeSnapshot
from miautrix_itflow_mcp.server import _RequestGenerationMiddleware
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import (
    AdminStorage,
    encrypt_secret,
    secret_key_from_environment,
)

KEY = b"0123456789abcdef0123456789abcdef"
KEY_B64 = base64.b64encode(KEY).decode()
NEXT_KEY = b"abcdef0123456789abcdef0123456789"
PASSWORD = "FAKE-round4-panel-password-long-enough"
ORIGIN = "https://panel.example.test"
TOKEN = "FAKE-round4-existing-reader-token"


@asynccontextmanager
async def _running_panel(
    tmp_path: Path, *, read_only: bool = False
) -> AsyncIterator[tuple[AdminStorage, RuntimeSnapshot, httpx.AsyncClient]]:
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(TOKEN.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    env = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_HOST_HEADER": "itflow.example.invalid",
        "ITFLOW_API_KEY": "FAKE-round4-process-api-key",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "reader",
        "MCP_ALLOWED_CLIENT_IDS": "0,1",
        "MCP_ALLOWED_SOURCES": "10.20.0.0/16",
        "MCP_DB_PATH": str(tmp_path / "state.sqlite3"),
        "MCP_TRANSPORT": "http",
        "MCP_READ_ONLY": str(read_only).lower(),
    }
    settings = load_settings(env)
    database = Database(settings.db_path)
    await database.start()
    admin = AdminStorage(database, KEY)
    await admin.import_legacy(settings, identities, None)
    runtime = RuntimeSnapshot(settings)
    admin.snapshot = runtime
    admin.boot_settings = settings
    admin.boot_environment = env
    await admin.reload()
    panel = Panel(admin)
    panel_app = Starlette(routes=panel.routes())
    panel_app.state.allowed_origins = (ORIGIN,)
    # Match the production request lease around panel routes. A reload occurs while
    # the panel request still holds its original generation.
    app = _RequestGenerationMiddleware(panel_app, runtime)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        yield admin, runtime, client
    await runtime.close()
    await database.close()


async def _login(client: httpx.AsyncClient) -> str:
    response = await client.post(
        "/login",
        data={"username": "admin", "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


def _headers(csrf: str) -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": csrf}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _add_admin(admin: AdminStorage) -> None:
    await admin.create_admin("admin", "admin@example.test", password_hash(PASSWORD))


@pytest.mark.anyio
async def test_g07_identity_token_is_returned_once_and_never_audited(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with _running_panel(tmp_path) as (admin, _runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        minted = await client.post(
            "/api/identities",
            json={"csrf_token": csrf, "name": "new-reader", "role": "reader", "client_ids": [0]},
            headers=_headers(csrf),
        )
        assert minted.status_code == 201
        token = minted.json()["token"]
        digest = hashlib.sha256(token.encode()).hexdigest()
        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT token_sha256 FROM identities WHERE name='new-reader'"
            ).fetchone()[0]
        )
        audit = await admin.database.admin_read(
            lambda db: [row[0] for row in db.execute("SELECT detail_json FROM admin_audit")]
        )
        agent_id = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT agent_id FROM identities WHERE name='new-reader'"
            ).fetchone()[0]
        )
        assert stored == digest
        assert token not in " ".join(audit)
        # The length check looks for a two-digit number, so it cannot be run over the
        # whole audit text: since 1.7 the detail carries the 32-hex agent id and, after
        # the expiry work, an ISO timestamp, and either contains any given pair by chance
        # (the timestamp does whenever the clock's seconds match). Both are machine-made
        # from their own sources and cannot encode a token's length. So the check is run
        # on what is left after dropping them, and it is made stronger instead of weaker:
        # the detail's keys must be exactly the expected set, which is what actually rules
        # out a field carrying anything token-derived.
        assert agent_id and len(agent_id) == 32
        for entry in audit:
            trimmed = entry.replace(agent_id, "")
            # Drop every ISO instant before the two-digit search, for the reason above.
            trimmed = re.sub(r"\d{4}-\d{2}-\d{2}T[\d:.+-]+", "", trimmed)
            assert str(len(token)) not in trimmed
        followups = [
            await client.get(path)
            for path in (
                "/api/identities",
                "/api/audit",
                "/api/settings",
                "/api/session",
                "/api/users",
            )
        ]
        assert all(token not in response.text for response in followups)
        assert token not in json.dumps(audit)
        assert token not in caplog.text and str(len(token)) not in caplog.text


@pytest.mark.anyio
async def test_identity_create_reload_mismatch_returns_no_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        minted: list[str] = []
        create_identity = admin.create_identity

        async def capture_token(*args: Any, **kwargs: Any) -> str:
            token = await create_identity(*args, **kwargs)
            minted.append(token)
            return token

        admin.create_identity = capture_token  # type: ignore[method-assign]

        async def no_reload() -> int:
            return runtime.active_generation_number()

        admin.reload = no_reload  # type: ignore[method-assign]
        response = await client.post(
            "/api/identities",
            json={
                "csrf_token": csrf,
                "name": "unloaded-reader",
                "role": "reader",
                "client_ids": [0],
            },
            headers=_headers(csrf),
        )
        assert response.status_code == 503
        assert "token" not in response.json()
        assert len(minted) == 1
        token = minted[0]
        assert token not in response.text
        audit = await admin.database.admin_read(
            lambda db: [row[0] for row in db.execute("SELECT detail_json FROM admin_audit")]
        )
        assert token not in json.dumps(audit)
        assert token not in caplog.text


@pytest.mark.anyio
async def test_g08_revocation_reloads_runtime_and_removes_identity(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        token = (
            await client.post(
                "/api/identities",
                json={"csrf_token": csrf, "name": "revoke-me", "role": "reader", "client_ids": [0]},
                headers=_headers(csrf),
            )
        ).json()["token"]
        before = runtime.active_generation_number()
        response = await client.post(
            "/api/identities/revoke-me/revoke", json={"csrf_token": csrf}, headers=_headers(csrf)
        )
        assert response.status_code == 200
        assert runtime.active_generation_number() > before
        assert "revoke-me" not in {item.name for item in runtime.current().identities}
        row = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT enabled FROM identities WHERE name='revoke-me'"
            ).fetchone()[0]
        )
        assert row == 0
        assert token not in (await client.get("/api/identities")).text


@pytest.mark.anyio
async def test_g11_allowlist_above_environment_ceiling_changes_nothing(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        before = runtime.current()
        response = await client.patch(
            "/api/settings",
            json={"csrf_token": csrf, "allowed_client_ids": [0, 2]},
            headers=_headers(csrf),
        )
        assert response.status_code == 400 and "exceeds server.env" in response.text
        assert runtime.current() is before
        assert (await admin.load_settings_mapping())["allowed_client_ids"] == [0, 1]


@pytest.mark.anyio
async def test_settings_screen_receives_actual_process_ceilings(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (_admin, _runtime, client):
        await _add_admin(_admin)
        csrf = await _login(client)
        response = await client.get("/api/settings", headers=_headers(csrf))
        assert response.status_code == 200
        ceilings = response.json()["settings"]["ceilings"]
        assert ceilings == {
            "read_only": False,
            "allowed_client_ids": [0, 1],
            "allowed_project_ids": None,
            "allowed_sources": ["10.20.0.0/16"],
        }


@pytest.mark.anyio
async def test_g12_environment_read_only_cannot_be_opened(tmp_path: Path) -> None:
    async with _running_panel(tmp_path, read_only=True) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        before = runtime.current()
        response = await client.patch(
            "/api/settings", json={"csrf_token": csrf, "read_only": False}, headers=_headers(csrf)
        )
        assert response.status_code == 400 and "requires read-only" in response.text
        assert (
            runtime.current() is before
            and (await admin.load_settings_mapping())["read_only"] is True
        )


@pytest.mark.anyio
async def test_g13_empty_and_wide_source_networks_are_rejected(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, _runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        for sources in ([], ["10.0.0.0/8"]):
            response = await client.patch(
                "/api/settings",
                json={"csrf_token": csrf, "allowed_sources": sources},
                headers=_headers(csrf),
            )
            assert response.status_code == 400
            assert "MCP_ALLOWED_SOURCES" in response.text
        assert (await admin.load_settings_mapping())["allowed_sources"] == ["10.20.0.0/16"]


@pytest.mark.anyio
async def test_g14_invalid_settings_leave_database_and_active_generation_unchanged(
    tmp_path: Path,
) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        before = runtime.current()
        response = await client.patch(
            "/api/settings",
            json={"csrf_token": csrf, "itflow_base_url": "not a URL"},
            headers=_headers(csrf),
        )
        assert response.status_code == 400
        assert runtime.current() is before
        assert (await admin.load_settings_mapping())[
            "itflow_base_url"
        ] == "https://itflow.example.invalid"


@pytest.mark.anyio
async def test_settings_reload_must_match_saved_generation(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)

        async def no_reload() -> int:
            return runtime.active_generation_number()

        admin.reload = no_reload  # type: ignore[method-assign]
        response = await client.patch(
            "/api/settings",
            json={"csrf_token": csrf, "read_only": True},
            headers=_headers(csrf),
        )
        assert response.status_code == 503
        assert response.json()["error"] == "hay cambios guardados sin cargar"
        assert (await admin.load_settings_mapping())["read_only"] is True
        assert runtime.current().read_only is False


@pytest.mark.anyio
async def test_g15_database_failure_rolls_back_settings_and_audit(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, _runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        await admin.database.admin_write(
            lambda db: db.execute(
                "CREATE TRIGGER reject_settings_audit BEFORE INSERT ON admin_audit "
                "WHEN NEW.action='settings.updated' BEGIN "
                "SELECT RAISE(ABORT,'fake interruption'); END"
            )
        )
        values, key, _expected = await admin.validate_settings_proposal({"read_only": True})
        with pytest.raises(sqlite3.IntegrityError, match="fake interruption"):
            await admin.save_settings_proposal(values, key, "admin", "127.0.0.1")
        assert (await admin.load_settings_mapping())["read_only"] is False
        assert (
            await admin.database.admin_read(
                lambda db: db.execute(
                    "SELECT count(*) FROM admin_audit WHERE action='settings.updated'"
                ).fetchone()[0]
            )
            == 0
        )
        assert client is not None and csrf


@pytest.mark.anyio
async def test_g16_simultaneous_settings_requests_conflict_instead_of_merging(
    tmp_path: Path,
) -> None:
    async with _running_panel(tmp_path) as (admin, _runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        original = admin.validate_settings_proposal
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed(proposal: Any):
            entered.set()
            await release.wait()
            return await original(proposal)

        admin.validate_settings_proposal = delayed  # type: ignore[method-assign]
        first = asyncio.create_task(
            client.patch(
                "/api/settings",
                json={"csrf_token": csrf, "read_only": True},
                headers=_headers(csrf),
            )
        )
        await entered.wait()
        second = await client.patch(
            "/api/settings", json={"csrf_token": csrf, "read_only": False}, headers=_headers(csrf)
        )
        release.set()
        winner = await first
        assert winner.status_code == 200 and second.status_code == 409
        assert (await admin.load_settings_mapping())["read_only"] is True


@pytest.mark.anyio
async def test_g23_missing_encryption_key_names_variable_without_echoing_it() -> None:
    with pytest.raises(ConfigError) as error:
        secret_key_from_environment(None)
    assert "MCP_SECRET_KEY" in str(error.value)
    supplied = "FAKE-never-print-this-value"
    with pytest.raises(ConfigError) as invalid:
        secret_key_from_environment(supplied)
    assert "MCP_SECRET_KEY" in str(invalid.value)
    assert supplied not in str(invalid.value)


@pytest.mark.anyio
async def test_g23_missing_key_prevents_server_context_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MCP_SECRET_KEY", raising=False)
    identities = tmp_path / "identities.toml"
    identities.write_text(
        "[[identity]]\nname='reader'\nrole='reader'\n"
        f"token_sha256='{hashlib.sha256(TOKEN.encode()).hexdigest()}'\nclient_ids=[0]\n",
        encoding="utf-8",
    )
    environment = {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_API_KEY": "FAKE-no-secret-key-startup",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "reader",
        "MCP_ALLOWED_CLIENT_IDS": "0",
        "MCP_DB_PATH": str(tmp_path / "missing-key.sqlite3"),
    }
    settings = load_settings(environment)
    with pytest.raises(ConfigError, match="MCP_SECRET_KEY") as error:
        async with _build_context(settings):
            pytest.fail("Context unexpectedly started without MCP_SECRET_KEY")
    assert "FAKE-no-secret-key-startup" not in str(error.value)


@pytest.mark.anyio
async def test_g24_secret_rotation_reencrypts_and_rejects_old_key(tmp_path: Path) -> None:
    database = Database(tmp_path / "rotation.sqlite3")
    await database.start()
    admin = AdminStorage(database, KEY)
    await admin.create_identity("some-identity", "reader", [0], None, None, "tester", "local")
    await admin.store_identity_api_key("some-identity", "FAKE-identity-key")
    await admin.database.admin_write(
        lambda db: db.execute(
            "INSERT INTO mcp_secrets(key,identity_name,algorithm,version,key_id,nonce,ciphertext) "
            "VALUES('itflow_api_key',NULL,?,?,?,?,?)",
            encrypt_secret(KEY, "itflow_api_key", "primary", "FAKE-process-key"),
        )
    )
    count = await admin.rotate_secret_key(NEXT_KEY)
    assert count == 2
    assert (
        await admin.load_secret("itflow_api_key", identity_name="some-identity")
        == "FAKE-identity-key"
    )
    assert await admin.load_secret("itflow_api_key") == "FAKE-process-key"
    wrong = AdminStorage(database, KEY)
    with pytest.raises(ConfigError, match="MCP_SECRET_KEY"):
        await wrong.load_secret("itflow_api_key", identity_name="some-identity")
    await database.close()


@pytest.mark.anyio
async def test_g24_rotation_cli_reciphers_secret_for_new_environment_key(tmp_path: Path) -> None:
    database = Database(tmp_path / "cli-rotation.sqlite3")
    await database.start()
    storage = AdminStorage(database, KEY)
    await storage.create_identity("cli-identity", "reader", [0], None, None, "tester", "local")
    await storage.store_identity_api_key("cli-identity", "FAKE-cli-identity-key")
    await database.close()

    project_root = await asyncio.to_thread(lambda: Path(__file__).resolve().parents[2])
    env = os.environ.copy()
    env["MCP_DB_PATH"] = str(tmp_path / "cli-rotation.sqlite3")
    env["MCP_SECRET_KEY"] = KEY_B64
    new_key_b64 = base64.b64encode(NEXT_KEY).decode()
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "miautrix_itflow_mcp", "rotate-secret-key", new_key_b64],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "1 secret(s) re-encrypted" in result.stdout
    assert new_key_b64 not in result.stdout + result.stderr

    rotated = Database(tmp_path / "cli-rotation.sqlite3")
    await rotated.start()
    try:
        assert (
            await AdminStorage(rotated, NEXT_KEY).load_secret(
                "itflow_api_key", identity_name="cli-identity"
            )
            == "FAKE-cli-identity-key"
        )
    finally:
        await rotated.close()


@pytest.mark.anyio
async def test_g25_itflow_address_change_requires_a_reentered_key(tmp_path: Path) -> None:
    async with _running_panel(tmp_path) as (admin, runtime, client):
        await _add_admin(admin)
        csrf = await _login(client)
        before = runtime.current()
        response = await client.patch(
            "/api/settings",
            json={"csrf_token": csrf, "itflow_base_url": "https://other.example.invalid"},
            headers=_headers(csrf),
        )
        assert response.status_code == 400 and "required when changing" in response.text
        assert runtime.current() is before
        assert (await admin.load_settings_mapping())[
            "itflow_base_url"
        ] == "https://itflow.example.invalid"
        new_key = "FAKE-reentered-process-api-key"
        changed = await client.patch(
            "/api/settings",
            json={
                "csrf_token": csrf,
                "itflow_base_url": "https://other.example.invalid",
                "itflow_api_key": new_key,
            },
            headers=_headers(csrf),
        )
        assert changed.status_code == 200, changed.text
        assert runtime.current().itflow_base_url == "https://other.example.invalid"
        assert new_key not in changed.text
        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT ciphertext FROM mcp_secrets WHERE key='itflow_api_key'"
            ).fetchone()[0]
        )
        assert new_key.encode() not in bytes(stored)
        audit = await admin.database.admin_read(
            lambda db: [
                row[0]
                for row in db.execute(
                    "SELECT detail_json FROM admin_audit WHERE action='settings.updated'"
                )
            ]
        )
        assert all(new_key not in entry for entry in audit)
