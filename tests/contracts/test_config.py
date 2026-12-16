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
        "ITFLOW_HOST_HEADER": "flow.miautrix.tech",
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
    assert settings.itflow_decrypt_password is None
    assert [i.name for i in settings.identities] == ["reader-1", "codex-executor"]
    executor = settings.identity_named("codex-executor")
    assert executor is not None and executor.role is Role.EXECUTOR
    assert executor.project_ids == frozenset({12}) and executor.ticket_ids is None


def test_credential_metadata_scope_pairs_are_loaded_and_default_empty(
    env: dict[str, str], tmp_path: Path
) -> None:
    content = IDENTITIES.replace(
        'name = "reader-1"',
        'name = "reader-1"\nallowed_credential_scopes = [[12, 34], [0, 35]]',
    )
    env["MCP_IDENTITIES_FILE"] = str(write(tmp_path / "credential-scopes.toml", content))
    identities = load_settings(env).identities
    assert identities[0].allowed_credential_scopes == frozenset({(12, 34), (0, 35)})
    assert identities[1].allowed_credential_scopes == frozenset()


@pytest.mark.parametrize("value", ["[[17, 0]]", "[[true, 31]]", '[[17, "31"]]'])
def test_invalid_credential_metadata_scope_pairs_are_rejected(
    env: dict[str, str], tmp_path: Path, value: str
) -> None:
    content = IDENTITIES.replace(
        'name = "reader-1"',
        f'name = "reader-1"\nallowed_credential_scopes = {value}',
    )
    env["MCP_IDENTITIES_FILE"] = str(write(tmp_path / "invalid-credential-scopes.toml", content))
    assert "allowed_credential_scopes" in problems_of(env)


def test_optional_decrypt_password_from_environment_and_file(
    env: dict[str, str], tmp_path: Path
) -> None:
    value = "FAKE-DECRYPT-PASSWORD-ONLY-FOR-TESTS"
    env["ITFLOW_DECRYPT_PASSWORD"] = value
    settings = load_settings(env)
    assert settings.itflow_decrypt_password is not None
    assert settings.itflow_decrypt_password.reveal() == value
    assert value not in repr(settings)

    del env["ITFLOW_DECRYPT_PASSWORD"]
    path = write(tmp_path / "decrypt-password", value + "\n")
    env["ITFLOW_DECRYPT_PASSWORD_FILE"] = str(path)
    assert load_settings(env).itflow_decrypt_password is not None


def test_decrypt_password_rejects_both_sources_and_bad_file_permissions(
    env: dict[str, str], tmp_path: Path
) -> None:
    secret = "FAKE-DECRYPT-PASSWORD-NOT-TO-ECHO"
    env["ITFLOW_DECRYPT_PASSWORD"] = secret
    env["ITFLOW_DECRYPT_PASSWORD_FILE"] = str(write(tmp_path / "decrypt", secret))
    output = problems_of(env)
    assert secret not in output
    assert "define only one" in output

    if os.name == "posix":
        del env["ITFLOW_DECRYPT_PASSWORD"]
        path = tmp_path / "permissive-decrypt"
        path.write_text(secret, encoding="utf-8")
        path.chmod(0o644)
        env["ITFLOW_DECRYPT_PASSWORD_FILE"] = str(path)
        output = problems_of(env)
        assert "permissions must be 0600 or stricter" in output
        assert secret not in output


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
    ("url", "expected"),
    [
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
        ("http://localhost", "http://127.0.0.1"),
        ("https://localhost:8443/itflow/", "https://127.0.0.1:8443/itflow"),
        ("http://[::1]:9000/itflow", "http://[::1]:9000/itflow"),
    ],
)
def test_http_is_accepted_on_loopback(env: dict[str, str], url: str, expected: str) -> None:
    env["ITFLOW_HOST_HEADER"] = "flow.miautrix.tech"
    env["ITFLOW_BASE_URL"] = url
    assert load_settings(env).itflow_base_url == expected


def test_url_with_credentials_is_rejected_without_echo(env: dict[str, str]) -> None:
    env["ITFLOW_BASE_URL"] = "https://admin:HUNTER2@itflow.example.com"
    text = problems_of(env)
    assert "ITFLOW_BASE_URL" in text and "HUNTER2" not in text


@pytest.mark.parametrize("url", ["http://example.com", "http://10.0.0.1", "http://[fd00::1]"])
def test_non_loopback_http_is_rejected(env: dict[str, str], url: str) -> None:
    env["ITFLOW_BASE_URL"] = url
    assert "only allowed for loopback" in problems_of(env)


def test_loopback_http_requires_valid_host_header(env: dict[str, str]) -> None:
    env["ITFLOW_BASE_URL"] = "http://127.0.0.1"
    del env["ITFLOW_HOST_HEADER"]
    assert "required when ITFLOW_BASE_URL is loopback" in problems_of(env)
    env["ITFLOW_HOST_HEADER"] = "bad/name"
    assert "must be a hostname" in problems_of(env)


@pytest.mark.parametrize(
    "bind",
    [
        "0.0.0.0",  # noqa: S104
        "itflow.example.com",
        "::",
        "8.8.8.8",
        "169.254.1.1",
        "172.32.0.1",
        "172.15.255.1",
        "192.0.2.10",
        "100.64.0.1",
        "fe80::1",
        "fe80::1%eth0",
        "2001:db8::1",
        "::ffff:10.0.0.5",
        "::ffff:8.8.8.8",
        "10.0.0.5/8",
        "[10.0.0.5]",
        "[127.0.0.1]",
        "[8.8.8.8]",
        "[fe80::1]",
        "[fd00::1",
        "fd00::1]",
    ],
)
def test_bind_must_be_loopback_or_private(env: dict[str, str], bind: str) -> None:
    env["MCP_BIND"] = bind
    text = problems_of(env)
    assert "MCP_BIND" in text
    assert bind == "::" or bind not in text  # "::" also occurs in the fixed rule text


def lan_env(env: dict[str, str], tmp_path: Path, bind: str) -> dict[str, str]:
    env.update(
        MCP_TRANSPORT="http",
        MCP_BIND=bind,
        MCP_TLS_CERT_FILE=str(write(tmp_path / "cert.pem", "FAKE-CERT")),
        MCP_TLS_KEY_FILE=str(write(tmp_path / "key.pem", "FAKE-KEY")),
        MCP_ALLOWED_HOSTS="mcp-flow.miautrix.tech,10.0.0.5:8765,mcp.lan.example:*",
        MCP_ALLOWED_SOURCES="10.0.0.0/24",
    )
    return env


@pytest.mark.parametrize(
    "bind", ["10.0.0.5", "172.16.0.1", "172.31.255.254", "192.168.7.9", "fd12:3456::5", "[fd00::1]"]
)
def test_private_bind_with_tls_and_hosts_is_accepted(
    env: dict[str, str], tmp_path: Path, bind: str
) -> None:
    loaded = load_settings(lan_env(env, tmp_path, bind))
    assert loaded.bind == bind.strip("[]")
    assert loaded.tls_cert_file == tmp_path / "cert.pem"
    assert loaded.tls_key_file == tmp_path / "key.pem"
    assert loaded.allowed_hosts == (
        "mcp-flow.miautrix.tech",
        "10.0.0.5:8765",
        "mcp.lan.example:*",
        "mcp-flow.miautrix.tech:8765",
    )


def test_network_bind_requires_public_mcp_hostname(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_HOSTS"] = "10.0.0.5:8765"
    assert "must include mcp-flow.miautrix.tech" in problems_of(lan)


def test_loopback_defaults_have_no_tls(env: dict[str, str]) -> None:
    settings = load_settings(env)
    assert settings.tls_cert_file is None and settings.tls_key_file is None


def test_loopback_bind_may_carry_tls(env: dict[str, str], tmp_path: Path) -> None:
    env["MCP_TLS_CERT_FILE"] = str(write(tmp_path / "cert.pem", "FAKE-CERT"))
    env["MCP_TLS_KEY_FILE"] = str(write(tmp_path / "key.pem", "FAKE-KEY"))
    assert load_settings(env).tls_key_file == tmp_path / "key.pem"


def test_localhost_bind_is_normalized_to_loopback_literal(env: dict[str, str]) -> None:
    env["MCP_BIND"] = "localhost"
    assert load_settings(env).bind == "127.0.0.1"


@pytest.mark.parametrize("drop", ["MCP_TLS_CERT_FILE", "MCP_TLS_KEY_FILE"])
def test_tls_files_come_in_pairs(env: dict[str, str], tmp_path: Path, drop: str) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    del lan[drop]
    text = problems_of(lan)
    assert "both or neither" in text and "10.0.0.5" not in text


def test_private_bind_without_tls_is_rejected(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    del lan["MCP_TLS_CERT_FILE"], lan["MCP_TLS_KEY_FILE"]
    text = problems_of(lan)
    assert "requires MCP_TLS_CERT_FILE" in text and "10.0.0.5" not in text


def test_private_bind_requires_explicit_hosts(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    del lan["MCP_ALLOWED_HOSTS"]
    assert "MCP_ALLOWED_HOSTS: required" in problems_of(lan)


@pytest.mark.parametrize(
    "hosts",
    [
        "*",
        "*:8765",
        "*.lan.example:*",
        "10.0.0.*:8765",
        "mcp*",
        "[fd00::*]:8765",
        "10.0.0.5:8765,*",
    ],
)
def test_private_bind_rejects_wildcard_hosts(
    env: dict[str, str], tmp_path: Path, hosts: str
) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_HOSTS"] = hosts
    text = problems_of(lan)
    assert "wildcard" in text and hosts not in text


def test_private_bind_allows_port_wildcard(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_HOSTS"] = "mcp-flow.miautrix.tech,10.0.0.5:*,[fd00::5]:*"
    assert load_settings(lan).allowed_hosts == (
        "mcp-flow.miautrix.tech",
        "10.0.0.5:*",
        "[fd00::5]:*",
        "mcp-flow.miautrix.tech:8765",
    )


def test_private_bind_is_validated_under_stdio_too(env: dict[str, str], tmp_path: Path) -> None:
    env["MCP_BIND"] = "10.0.0.5"
    text = problems_of(env)
    assert "requires MCP_TLS_CERT_FILE" in text and "MCP_ALLOWED_HOSTS: required" in text
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_TRANSPORT"] = "stdio"
    assert load_settings(lan).bind == "10.0.0.5"


def test_tls_problems_never_echo_values(env: dict[str, str], tmp_path: Path) -> None:
    env["MCP_TLS_CERT_FILE"] = str(tmp_path / "missing-cert.pem")
    env["MCP_TLS_KEY_FILE"] = str(tmp_path / "missing-key.pem")
    text = problems_of(env)
    assert "MCP_TLS_CERT_FILE: the file does not exist" in text
    assert "MCP_TLS_KEY_FILE: the file does not exist" in text
    assert "missing-cert" not in text and "missing-key" not in text and str(tmp_path) not in text


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_tls_key_must_not_be_group_or_world_accessible(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    Path(lan["MCP_TLS_KEY_FILE"]).chmod(0o640)
    text = problems_of(lan)
    assert "MCP_TLS_KEY_FILE: permissions" in text and str(tmp_path) not in text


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


def test_bracketed_ipv6_bind_is_stored_without_brackets(env: dict[str, str]) -> None:
    env["MCP_BIND"] = "[::1]"
    assert load_settings(env).bind == "::1"


def test_allowed_sources_default_is_empty(env: dict[str, str]) -> None:
    assert load_settings(env).allowed_sources == ()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10.0.0.0/24", ["10.0.0.0/24"]),
        ("192.168.7.9", ["192.168.7.9/32"]),
        ("10.0.0.0/16, 172.16.0.0/16", ["10.0.0.0/16", "172.16.0.0/16"]),
        ("fd12:3456:789a::/48", ["fd12:3456:789a::/48"]),
        ("fd12:3456:789a:1::5", ["fd12:3456:789a:1::5/128"]),
        ("127.0.0.0/8,::1", ["127.0.0.0/8", "::1/128"]),
    ],
)
def test_allowed_sources_accepted(
    env: dict[str, str], tmp_path: Path, raw: str, expected: list[str]
) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_SOURCES"] = raw
    assert [str(n) for n in load_settings(lan).allowed_sources] == expected


@pytest.mark.parametrize(
    "raw",
    [
        "0.0.0.0/0",
        "::/0",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/15",
        "fc00::/7",
        "fd12:3456::/32",
        "8.8.8.8",
        "8.8.8.0/24",
        "192.0.2.0/24",
        "169.254.0.0/16",
        "2001:db8::/48",
        "10.0.0.5/24",
        "::ffff:10.0.0.5",
        "::ffff:10.0.0.0/120",
        "10.0.0.0/33",
        "itflow.example.com",
        "[fd12:3456:789a::1]",
        "10.0.0.0/24,8.8.8.8",
    ],
)
def test_allowed_sources_rejected(env: dict[str, str], tmp_path: Path, raw: str) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_SOURCES"] = raw
    text = problems_of(lan)
    assert "MCP_ALLOWED_SOURCES" in text and raw not in text


def test_private_bind_requires_allowed_sources(env: dict[str, str], tmp_path: Path) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    del lan["MCP_ALLOWED_SOURCES"]
    text = problems_of(lan)
    assert "MCP_ALLOWED_SOURCES: required" in text and "10.0.0.5" not in text


@pytest.mark.parametrize("raw", [",", " , ,"])
def test_private_bind_rejects_blank_allowed_sources(
    env: dict[str, str], tmp_path: Path, raw: str
) -> None:
    lan = lan_env(env, tmp_path, "10.0.0.5")
    lan["MCP_ALLOWED_SOURCES"] = raw
    assert "MCP_ALLOWED_SOURCES: required" in problems_of(lan)


def test_loopback_bind_may_set_allowed_sources(env: dict[str, str]) -> None:
    env["MCP_ALLOWED_SOURCES"] = "192.168.7.0/24"
    assert [str(n) for n in load_settings(env).allowed_sources] == ["192.168.7.0/24"]
