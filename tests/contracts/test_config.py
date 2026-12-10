"""Configuration validation: bad input is rejected, secrets never leak."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import (
    ConfigError,
    Secret,
    Settings,
    hash_token,
    load_settings,
)
from miautrix_itflow_mcp.models import Role

API_KEY = "FAKE-API-KEY-DO-NOT-LEAK-0123456789"
TOKEN_HASH_A = hash_token("fake-token-a")
TOKEN_HASH_B = hash_token("fake-token-b")

IDENTITIES = f"""
[[identity]]
name = "reader-1"
role = "reader"
token_sha256 = "{TOKEN_HASH_A}"
client_ids = [0]

[[identity]]
name = "codex-executor"
role = "executor"
token_sha256 = "{TOKEN_HASH_B}"
client_ids = [0]
project_ids = [12]
"""


def write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    return path


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {
        "ITFLOW_BASE_URL": "https://itflow.example.com/",
        "ITFLOW_API_KEY": API_KEY,
        "MCP_IDENTITIES_FILE": str(write(tmp_path / "identities.toml", IDENTITIES)),
        "MCP_STDIO_IDENTITY": "reader-1",
        "MCP_ALLOWED_CLIENT_IDS": "0,12",
        "MCP_DB_PATH": str(tmp_path / "mcp.sqlite3"),
    }


def problems_of(env: dict[str, str]) -> str:
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    return "\n".join(info.value.problems)


def test_valid_configuration_and_defaults(env: dict[str, str]) -> None:
    settings = load_settings(env)
    assert settings.itflow_base_url == "https://itflow.example.com"
    assert settings.read_only is True
    assert settings.transport == "stdio"
    assert (settings.bind, settings.port) == ("127.0.0.1", 8765)
    assert settings.itflow_timeout_seconds == 20
    assert settings.allowed_client_ids == frozenset({0, 12})
    assert settings.allowed_project_ids is None
    assert settings.itflow_api_key.reveal() == API_KEY
    assert [i.name for i in settings.identities] == ["reader-1", "codex-executor"]
    executor = settings.identity_named("codex-executor")
    assert executor is not None and executor.role is Role.EXECUTOR
    assert executor.project_ids == frozenset({12}) and executor.ticket_ids is None


def test_settings_are_immutable(env: dict[str, str]) -> None:
    settings = load_settings(env)
    with pytest.raises(AttributeError):
        settings.read_only = False  # type: ignore[misc]
    with pytest.raises(TypeError):
        settings.itflow_status_map["x"] = 1  # type: ignore[index]


def test_identity_does_not_carry_the_token_hash(env: dict[str, str]) -> None:
    settings = load_settings(env)
    for identity in settings.identities:
        assert TOKEN_HASH_A not in repr(identity) and not hasattr(identity, "token_sha256")
    assert [c.identity_name for c in settings.credentials] == ["reader-1", "codex-executor"]
    assert settings.credentials[0].token_sha256 == TOKEN_HASH_A


def test_key_file_is_supported(env: dict[str, str], tmp_path: Path) -> None:
    del env["ITFLOW_API_KEY"]
    env["ITFLOW_API_KEY_FILE"] = str(write(tmp_path / "key", API_KEY + "\n"))
    assert load_settings(env).itflow_api_key.reveal() == API_KEY


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_key_file_must_be_private(env: dict[str, str], tmp_path: Path) -> None:
    del env["ITFLOW_API_KEY"]
    path = write(tmp_path / "key", API_KEY)
    path.chmod(0o644)
    env["ITFLOW_API_KEY_FILE"] = str(path)
    assert "0600" in problems_of(env)


def test_both_key_variables_set_is_an_error(env: dict[str, str], tmp_path: Path) -> None:
    env["ITFLOW_API_KEY_FILE"] = str(write(tmp_path / "key", API_KEY))
    assert "define only one" in problems_of(env)


def test_no_key_is_an_error(env: dict[str, str]) -> None:
    del env["ITFLOW_API_KEY"]
    assert "ITFLOW_API_KEY_FILE or ITFLOW_API_KEY" in problems_of(env)


@pytest.mark.parametrize(
    "url",
    ["http://itflow.example.com", "ftp://itflow.example.com", "itflow.example.com", "https://"],
)
def test_base_url_must_be_https_or_loopback_http(env: dict[str, str], url: str) -> None:
    env["ITFLOW_BASE_URL"] = url
    assert "ITFLOW_BASE_URL" in problems_of(env)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:8080", "http://localhost", "http://[::1]:9000/itflow"]
)
def test_http_is_accepted_on_loopback(env: dict[str, str], url: str) -> None:
    env["ITFLOW_BASE_URL"] = url
    assert load_settings(env).itflow_base_url == url


def test_url_with_credentials_is_rejected_without_echo(env: dict[str, str]) -> None:
    env["ITFLOW_BASE_URL"] = "https://admin:HUNTER2@itflow.example.com"
    text = problems_of(env)
    assert "ITFLOW_BASE_URL" in text and "HUNTER2" not in text


@pytest.mark.parametrize("bind", ["0.0.0.0", "192.168.1.10", "itflow.example.com", "::"])  # noqa: S104
def test_bind_must_be_loopback(env: dict[str, str], bind: str) -> None:
    env["MCP_BIND"] = bind
    assert "MCP_BIND" in problems_of(env)


@pytest.mark.parametrize("port", ["0", "70000", "abc", "-1"])
def test_port_must_be_valid(env: dict[str, str], port: str) -> None:
    env["MCP_PORT"] = port
    assert "MCP_PORT" in problems_of(env)


@pytest.mark.parametrize("status_map", ["blocked=4", "blocked=5", "blocked=0", "blocked", "x=3"])
def test_status_map_rejects_resolved_closed_and_junk(env: dict[str, str], status_map: str) -> None:
    env["ITFLOW_STATUS_MAP"] = status_map
    assert "ITFLOW_STATUS_MAP" in problems_of(env)


def test_status_map_valid(env: dict[str, str]) -> None:
    env["ITFLOW_STATUS_MAP"] = "blocked=3"
    assert dict(load_settings(env).itflow_status_map) == {"blocked": 3}


def test_unknown_variable_is_an_error(env: dict[str, str]) -> None:
    env["MCP_READONLY"] = "false"
    assert "MCP_READONLY: unknown variable" in problems_of(env)


def test_booleans_lists_and_transport_are_validated(env: dict[str, str]) -> None:
    env.update(
        MCP_READ_ONLY="maybe",
        MCP_ALLOWED_CLIENT_IDS="0,x",
        MCP_ALLOWED_PROJECT_IDS="0",
        MCP_TRANSPORT="websocket",
        ITFLOW_TIMEOUT_SECONDS="-3",
        ITFLOW_APPROVER_USER_ID="0",
    )
    text = problems_of(env)
    for name in (
        "MCP_READ_ONLY",
        "MCP_ALLOWED_CLIENT_IDS",
        "MCP_ALLOWED_PROJECT_IDS",
        "MCP_TRANSPORT",
        "ITFLOW_TIMEOUT_SECONDS",
        "ITFLOW_APPROVER_USER_ID",
    ):
        assert name in text


def test_stdio_requires_a_known_identity(env: dict[str, str]) -> None:
    env["MCP_STDIO_IDENTITY"] = "nobody"
    assert "MCP_STDIO_IDENTITY" in problems_of(env)
    del env["MCP_STDIO_IDENTITY"]
    assert "MCP_STDIO_IDENTITY" in problems_of(env)
    env["MCP_TRANSPORT"] = "http"
    assert load_settings(env).transport == "http"


def test_every_problem_is_reported_at_once(env: dict[str, str]) -> None:
    env.update(ITFLOW_BASE_URL="http://itflow.example.com", MCP_BIND="0.0.0.0", MCP_PORT="0")  # noqa: S104
    del env["MCP_DB_PATH"]
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    assert len(info.value.problems) >= 4
    assert str(len(info.value.problems)) in str(info.value)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            f'[[identity]]\nname="x"\nrole="admin"\ntoken_sha256="{TOKEN_HASH_A}"\nclient_ids=[0]\n',
            "'role'",
        ),
        (
            f'[[identity]]\nname="x"\nrole="executor"\ntoken_sha256="{TOKEN_HASH_A}"\nclient_ids=[0]\n',
            "executor needs",
        ),
        (
            f'[[identity]]\nname="x"\nrole="executor"\ntoken_sha256="{TOKEN_HASH_A}"\n'
            "client_ids=[0]\nticket_ids=[]\n",
            "executor needs",
        ),
        (
            f'[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_A}"\nclient_ids=[0]\n'
            f'[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_B}"\nclient_ids=[0]\n',
            "duplicate identity name",
        ),
        (
            f'[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_A}"\nclient_ids=[0]\n'
            f'[[identity]]\nname="y"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_A.upper()}"\n'
            "client_ids=[0]\n",
            "duplicate token hash",
        ),
        ('[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="abc"\nclient_ids=[0]\n', "64 hex"),
        (
            f'[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_A}"\n',
            "'client_ids' is required",
        ),
        (
            f'[[identity]]\nname="x"\nrole="reader"\ntoken_sha256="{TOKEN_HASH_A}"\n'
            "client_ids=[0]\nextra=1\n",
            "unknown keys",
        ),
        ("this is = not [ toml", "not valid"),
        ("", "at least one"),
    ],
)
def test_identities_file_is_validated(
    env: dict[str, str], tmp_path: Path, content: str, expected: str
) -> None:
    env["MCP_IDENTITIES_FILE"] = str(write(tmp_path / "bad.toml", content))
    env["MCP_TRANSPORT"] = "http"
    assert expected in problems_of(env)


def test_missing_identities_file(env: dict[str, str], tmp_path: Path) -> None:
    env["MCP_IDENTITIES_FILE"] = str(tmp_path / "missing.toml")
    assert "cannot be read" in problems_of(env)


def test_secrets_never_leak_in_errors_or_repr(env: dict[str, str], tmp_path: Path) -> None:
    settings = load_settings(env)
    shown = repr(settings) + str(settings.itflow_api_key) + repr(settings.credentials)
    assert API_KEY not in shown
    assert TOKEN_HASH_A not in shown and TOKEN_HASH_B not in shown
    assert API_KEY not in repr(Secret(API_KEY))

    env["ITFLOW_API_KEY_FILE"] = str(write(tmp_path / "key", API_KEY))  # both set: error path
    env["ITFLOW_BASE_URL"] = "http://itflow.example.com"
    env["MCP_IDENTITIES_FILE"] = str(
        write(tmp_path / "dup.toml", IDENTITIES.replace("reader-1", "codex-executor"))
    )
    with pytest.raises(ConfigError) as info:
        load_settings(env)
    everything = str(info.value) + repr(info.value) + "".join(info.value.problems)
    assert API_KEY not in everything
    assert TOKEN_HASH_A not in everything and TOKEN_HASH_B not in everything


def test_settings_type_is_exposed(env: dict[str, str]) -> None:
    assert isinstance(load_settings(env), Settings)
