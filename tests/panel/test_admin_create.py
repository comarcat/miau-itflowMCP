from __future__ import annotations

import asyncio
import base64
import sqlite3
from io import StringIO

import httpx
import pytest
from starlette.applications import Starlette

from miautrix_itflow_mcp.__main__ import main
from miautrix_itflow_mcp.panel import Panel, password_hash
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

PASSWORD = "fake-install-password-long-enough"
SECRET = base64.b64encode(b"fake-installer-cookie-key-32byte").decode()
ORIGIN = "https://panel.example.test"


async def _create_user(database_path) -> None:
    database = Database(database_path)
    await database.start()
    try:
        await AdminStorage(database, base64.b64decode(SECRET)).create_admin(
            "existing", "a@example.test", password_hash(PASSWORD)
        )
    finally:
        await database.close()


async def _create_schema(database_path) -> None:
    database = Database(database_path)
    await database.start()
    await database.close()


@pytest.mark.anyio
async def test_admin_create_from_stdin_then_panel_login_succeeds(
    tmp_path, monkeypatch, capsys
) -> None:
    database_path = tmp_path / "clean.sqlite3"
    database = Database(database_path)
    await database.start()
    await database.close()
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv",
        ["miautrix-itflow-mcp", "admin-create", "first-admin", "admin@example.test"],
    )
    monkeypatch.setattr("sys.stdin", StringIO(PASSWORD + "\n"))
    assert await asyncio.to_thread(main) == 0
    output = capsys.readouterr()
    assert output.out == "Administrator created.\n"
    assert PASSWORD not in output.out and PASSWORD not in output.err

    database = Database(database_path)
    await database.start()
    admin = AdminStorage(database, base64.b64decode(SECRET))
    user = await database.admin_read(
        lambda db: db.execute("SELECT username,email,password_hash FROM admin_users").fetchone()
    )
    assert user[0:2] == ("first-admin", "admin@example.test")
    assert PASSWORD not in user[2]
    event = await database.admin_read(
        lambda db: db.execute("SELECT actor,action,source,detail_json FROM admin_audit").fetchone()
    )
    assert tuple(event) == (
        "installer",
        "admin.created",
        "installer",
        '{"username":"first-admin"}',
    )
    assert PASSWORD not in event[3]
    panel = Panel(admin)
    app = Starlette(routes=panel.routes())
    app.state.allowed_origins = (ORIGIN,)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        response = await client.post(
            "/login",
            data={"username": "first-admin", "password": PASSWORD},
            headers={"Origin": ORIGIN},
        )
        assert response.status_code == 200
        assert response.headers["set-cookie"].startswith("mcp_admin_session=")
    await database.close()


def test_admin_create_rejects_duplicate_without_echoing_stdin(
    tmp_path, monkeypatch, capsys
) -> None:
    database_path = tmp_path / "existing.sqlite3"
    asyncio.run(_create_schema(database_path))
    asyncio.run(_create_user(database_path))
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv", ["miautrix-itflow-mcp", "admin-create", "existing", "a@example.test"]
    )
    monkeypatch.setattr("sys.stdin", StringIO(PASSWORD + "\n"))
    assert main() == 2
    output = capsys.readouterr()
    assert output.err.strip() == "Administrator already exists."
    assert PASSWORD not in output.out + output.err


def test_admin_create_requires_migration_and_secret_key(tmp_path, monkeypatch, capsys) -> None:
    old_schema = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(old_schema)
    connection.execute("PRAGMA user_version=4")
    connection.close()
    monkeypatch.setenv("MCP_DB_PATH", str(old_schema))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv", ["miautrix-itflow-mcp", "admin-create", "first-admin", "admin@example.test"]
    )
    monkeypatch.setattr("sys.stdin", StringIO(PASSWORD + "\n"))
    assert main() == 2
    migration_error = capsys.readouterr()
    assert "administration migration is not applied" in migration_error.err
    assert PASSWORD not in migration_error.out + migration_error.err

    migrated = tmp_path / "migrated.sqlite3"
    asyncio.run(_create_schema(migrated))
    monkeypatch.setenv("MCP_DB_PATH", str(migrated))
    monkeypatch.delenv("MCP_SECRET_KEY")
    monkeypatch.setattr("sys.stdin", StringIO(PASSWORD + "\n"))
    assert main() == 2
    key_error = capsys.readouterr()
    assert "MCP_SECRET_KEY" in key_error.err
    assert PASSWORD not in key_error.out + key_error.err


def test_admin_create_terminal_password_is_confirmed_without_echo(
    tmp_path, monkeypatch, capsys
) -> None:
    database_path = tmp_path / "terminal.sqlite3"
    asyncio.run(_create_schema(database_path))
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv",
        ["miautrix-itflow-mcp", "admin-create", "terminal-admin", "admin@example.test"],
    )

    class TerminalInput(StringIO):
        def isatty(self) -> bool:
            return True

    prompts: list[str] = []

    def hidden_prompt(prompt: str) -> str:
        prompts.append(prompt)
        return PASSWORD

    monkeypatch.setattr("sys.stdin", TerminalInput(""))
    monkeypatch.setattr("getpass.getpass", hidden_prompt)
    assert main() == 0
    output = capsys.readouterr()
    assert prompts == ["Password: ", "Confirm password: "]
    assert PASSWORD not in output.out + output.err


def test_admin_create_rejects_short_password_without_echo_or_length(
    tmp_path, monkeypatch, capsys
) -> None:
    database_path = tmp_path / "short.sqlite3"
    asyncio.run(_create_schema(database_path))
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv",
        ["miautrix-itflow-mcp", "admin-create", "short-admin", "admin@example.test"],
    )
    short_password = "fake-short-15ch"
    assert len(short_password) < 16
    monkeypatch.setattr("sys.stdin", StringIO(short_password + "\n"))
    assert main() == 2
    output = capsys.readouterr()
    assert output.err.strip() == "The password does not meet the minimum length requirement."
    assert short_password not in output.out + output.err
    assert "16" not in output.out + output.err


def test_admin_create_names_password_confirmation_failure_without_echo_or_length(
    tmp_path, monkeypatch, capsys
) -> None:
    database_path = tmp_path / "confirmation.sqlite3"
    asyncio.run(_create_schema(database_path))
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv",
        ["miautrix-itflow-mcp", "admin-create", "first-admin", "admin@example.test"],
    )

    class TerminalInput(StringIO):
        def isatty(self) -> bool:
            return True

    first = "fake-first-password-value"
    second = "fake-second-password-value"
    answers = iter((first, second))
    monkeypatch.setattr("sys.stdin", TerminalInput(""))
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(answers))

    assert main() == 2
    output = capsys.readouterr()
    assert output.err.strip() == "The two password entries did not match."
    assert first not in output.out + output.err
    assert second not in output.out + output.err
    assert str(len(first)) not in output.out + output.err
    assert str(len(second)) not in output.out + output.err


def test_admin_create_names_the_running_service_when_the_database_is_locked(
    tmp_path, monkeypatch, capsys
) -> None:
    """ERR-062: the lock message must tell root to stop the service first."""
    database_path = tmp_path / "locked.sqlite3"
    asyncio.run(_create_schema(database_path))
    monkeypatch.setenv("MCP_DB_PATH", str(database_path))
    monkeypatch.setenv("MCP_SECRET_KEY", SECRET)
    monkeypatch.setattr(
        "sys.argv",
        ["miautrix-itflow-mcp", "admin-create", "locked-admin", "admin@example.test"],
    )
    password = "fake-password-long-enough-here"
    monkeypatch.setattr("sys.stdin", StringIO(password + "\n"))

    async def refuse(self) -> None:
        raise RuntimeError("The database is already in use by another instance.")

    monkeypatch.setattr(Database, "start", refuse)

    assert main() == 2
    output = capsys.readouterr()
    combined = output.out + output.err
    assert "while it runs" in output.err
    assert "systemctl stop miautrix-itflow-mcp.service" in output.err
    assert "systemctl start miautrix-itflow-mcp.service" in output.err
    assert "Administrator could not be created safely." not in output.err
    assert password not in combined
