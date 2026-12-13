"""Secret-safe credential tools, permissions, and client-only decrypt configuration."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.config import ConfigError, load_settings
from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.entities import Credential
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import Role


@pytest.mark.anyio
async def test_reader_cannot_write_credentials_and_each_refusal_is_audited(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER) as kit:
        for name, arguments in (
            (
                "create_credential",
                {"name": "Blocked", "operation_id": "reader-create-credential-01"},
            ),
            (
                "update_credential",
                {
                    "credential_id": 1,
                    "client_id": 0,
                    "name": "Blocked",
                    "operation_id": "reader-update-credential-01",
                },
            ),
        ):
            result = await kit.call(name, **arguments)
            assert result.error and result.error.code is ErrorCode.FORBIDDEN
        assert kit.fake.calls[WriteEndpoint.CREDENTIALS_CREATE.value] == 0
        assert kit.fake.calls[WriteEndpoint.CREDENTIALS_UPDATE.value] == 0
        connection = kit._database._db()  # type: ignore[union-attr]
        rows = connection.execute(
            "SELECT tool, outcome, error_code FROM audit WHERE identity='reader' "
            "AND tool IN ('create_credential','update_credential')"
        ).fetchall()
        assert {(row[0], row[1], row[2]) for row in rows} == {
            ("create_credential", "denied", "forbidden"),
            ("update_credential", "denied", "forbidden"),
        }


@pytest.mark.anyio
async def test_out_of_scope_credential_is_silently_filtered(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed(
            "credentials",
            credential_id=8,
            credential_name="Hidden credential",
            credential_client_id=18,
            credential_password="FAKE-PASSWORD",
            credential_otp_secret="FAKE-OTP",
        )
        result = await kit.call("list_credentials")
        assert result.ok
        assert result.data == {"items": []}
        assert "Hidden credential" not in json.dumps(result.model_dump())


@pytest.mark.anyio
async def test_out_of_scope_update_matches_missing_credential(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed(
            "credentials",
            credential_id=8,
            credential_name="Hidden",
            credential_client_id=18,
            credential_password="FAKE-PASSWORD",
        )
        hidden = await kit.call(
            "update_credential",
            credential_id=8,
            client_id=18,
            name="Changed",
            operation_id="hidden-credential-update-001",
        )
        missing = await kit.call(
            "update_credential",
            credential_id=999,
            client_id=18,
            name="Changed",
            operation_id="missing-credential-update-001",
        )
        hidden_data = hidden.model_dump()
        missing_data = missing.model_dump()
        hidden_data["operation_id"] = None
        missing_data["operation_id"] = None
        assert hidden_data == missing_data


@pytest.mark.anyio
async def test_every_credential_tool_result_drops_password_and_otp(tmp_path: Path) -> None:
    password, otp = "FAKE-STORED-PASSWORD-7baf", "FAKE-STORED-OTP-2d0c"
    async with ToolKit(
        tmp_path, role=Role.ORCHESTRATOR, scopes={"client_ids": [0, 17], "project_ids": [1]}
    ) as kit:
        kit.fake.seed_client(client_id=17)
        row = kit.fake.seed(
            "credentials",
            credential_id=7,
            credential_name="Synthetic account",
            credential_client_id=17,
            credential_username="operator",
            credential_password=password,
            credential_otp_secret=otp,
            credential_uri="https://example.invalid/login",
        )
        results = [
            await kit.call("list_credentials"),
            await kit.call(
                "create_credential",
                name="Generated",
                client_id=17,
                operation_id="create-credential-002",
            ),
            await kit.call(
                "update_credential",
                credential_id=7,
                client_id=17,
                name="Updated",
                operation_id="update-credential-002",
            ),
        ]
        assert row["credential_password"] == password
        assert row["credential_otp_secret"] == otp
        rotated = await kit.call(
            "update_credential",
            credential_id=7,
            client_id=17,
            rotate_password=True,
            operation_id="rotate-credential-002",
        )
        results.append(rotated)
        explicit_rotation_password = "FAKE-EXPLICIT-ROTATION-FROM-THE-MODEL"
        explicit_rotation = await kit.call(
            "update_credential",
            credential_id=7,
            client_id=17,
            password=explicit_rotation_password,
            operation_id="explicit-rotate-credential-002",
        )
        results.append(explicit_rotation)
        for result in results:
            rendered = json.dumps(result.model_dump(), sort_keys=True)
            assert password not in rendered
            assert otp not in rendered
            assert explicit_rotation_password not in rendered
        assert results[1].ok
        assert results[1].warnings == ("The credential secret was not verified by re-reading it.",)
        assert rotated.ok
        assert rotated.warnings == ("The credential secret was not verified by re-reading it.",)
        assert explicit_rotation.ok
        assert explicit_rotation.warnings == (
            "The credential secret was not verified by re-reading it.",
        )
        assert row["credential_password"] == explicit_rotation_password
        stored = kit.fake.rows["credentials"][-1]
        assert len(stored["credential_password"]) == 32
        assert set(stored["credential_password"]) <= set(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        )
        assert stored["credential_password"] != password


def test_credential_entity_never_carries_secret_fields() -> None:
    password, otp = "ENTITY-SECRET-PASSWORD", "ENTITY-SECRET-OTP"
    entity = Credential.from_api(
        {
            "credential_id": "2",
            "credential_name": "Fixture",
            "credential_client_id": "0",
            "credential_password": password,
            "credential_otp_secret": otp,
        }
    )
    rendered = repr(entity.to_data())
    assert password not in rendered and otp not in rendered
    assert entity.to_data()["has_otp"] is True
    assert "credential_password" not in entity.to_data()
    assert "credential_otp_secret" not in entity.to_data()
    assert not hasattr(entity, "credential_password")
    assert not hasattr(entity, "credential_otp_secret")


def test_decrypt_password_is_masked_and_invalid_values_are_not_echoed(tmp_path: Path) -> None:
    secret = "FAKE-DECRYPT-VALUE-DO-NOT-LEAK"
    env_path = tmp_path / "identities.toml"
    env_path.write_text(
        '[[identity]]\nname="reader"\nrole="reader"\n'
        'token_sha256="' + "a" * 64 + '"\nclient_ids=[0]\n',
        encoding="utf-8",
    )
    env = {
        "ITFLOW_BASE_URL": "https://flow.example.invalid",
        "ITFLOW_API_KEY": "fake-test-key",
        "ITFLOW_DECRYPT_PASSWORD": secret,
        "MCP_ALLOWED_CLIENT_IDS": "0",
        "MCP_DB_PATH": str(tmp_path / "db.sqlite"),
        "MCP_IDENTITIES_FILE": str(env_path),
        "MCP_STDIO_IDENTITY": "reader",
    }
    settings = load_settings(env)
    assert secret not in repr(settings)
    assert secret not in str(settings.itflow_decrypt_password)
    assert secret not in json.dumps({"settings": repr(settings)})
    bad = dict(env, ITFLOW_DECRYPT_PASSWORD="FAKE INVALID DECRYPT VALUE")
    with pytest.raises(ConfigError) as error:
        load_settings(bad)
    assert "FAKE INVALID DECRYPT VALUE" not in str(error.value)
    assert "FAKE INVALID DECRYPT VALUE" not in repr(error.value.problems)


@pytest.mark.anyio
async def test_credentials_are_not_registered_without_decrypt_password(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, credentials_enabled=False) as kit:
        listed = await kit._client.list_tools()  # type: ignore[union-attr]
        names = {tool.name for tool in listed.tools}
        assert not {"list_credentials", "create_credential", "update_credential"} & names
        health = await kit.call("itflow_health")
        assert health.data["credentials_configured"] is False
        with pytest.raises(AppError) as error:
            await kit.app.api.read_all(ReadEndpoint.CREDENTIALS)
        assert error.value.code is ErrorCode.UNSUPPORTED
        assert kit.fake.calls[ReadEndpoint.CREDENTIALS.value] == 0


@pytest.mark.anyio
async def test_both_password_modes_and_oversize_are_rejected_before_post(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR) as kit:
        both = await kit.call(
            "create_credential",
            name="Both",
            password="clear",
            generate_length=32,
            operation_id="both-modes-credential-001",
        )
        assert both.error and both.error.code is ErrorCode.INVALID_INPUT
        update_both = await kit.call(
            "update_credential",
            credential_id=1,
            client_id=0,
            password="clear",
            generate_length=32,
            operation_id="both-update-modes-credential-001",
        )
        assert update_both.error and update_both.error.code is ErrorCode.INVALID_INPUT
        before = len([r for r in kit.fake.requests if r["method"] == "POST"])
        long = "x" * 351
        too_long = await kit.call(
            "create_credential", name="Too long", password=long, operation_id="long-credential-001"
        )
        assert too_long.error and too_long.error.code is ErrorCode.INVALID_INPUT
        after = len([r for r in kit.fake.requests if r["method"] == "POST"])
        assert after == before


@pytest.mark.anyio
async def test_caller_cannot_override_client_decrypt_password(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    injected = "CALLER-SUPPLIED-DECRYPT-SECRET"
    async with ToolKit(tmp_path, role=Role.ORCHESTRATOR) as kit:
        result = await kit.call(
            "create_credential",
            name="Injected",
            operation_id="injected-credential-001",
            api_key_decrypt_password=injected,
        )
        assert result.error and result.error.code is ErrorCode.INVALID_INPUT
        request_count = len(kit.fake.requests)
        await kit.app.api.write(
            WriteEndpoint.CREDENTIALS_CREATE,
            {
                "credential_name": "Body spoof",
                "credential_password": "generated",
                "api_key_decrypt_password": injected,
            },
        )
        request = kit.fake.requests[-1]
        assert request["body"]["api_key_decrypt_password"] == kit.fake.decrypt_password
        assert injected not in json.dumps(request)
        assert len(kit.fake.requests) == request_count + 1
        assert injected not in caplog.text


@pytest.mark.anyio
async def test_explicit_password_is_hashed_in_audit_and_never_returned(tmp_path: Path) -> None:
    password = "FAKE-EXPLICIT-PASSWORD-FROM-THE-MODEL"
    async with ToolKit(
        tmp_path,
        role=Role.ORCHESTRATOR,
        scopes={"client_ids": [17], "project_ids": [1]},
    ) as kit:
        decrypt = kit.fake.decrypt_password
        kit.fake.seed_client(client_id=17)
        result = await kit.call(
            "create_credential",
            name="Explicit fixture",
            client_id=17,
            password=password,
            operation_id="explicit-credential-001",
        )
        assert result.ok
        assert password not in json.dumps(result.model_dump())
        assert decrypt not in json.dumps(result.model_dump())
        connection = kit._database._db()  # type: ignore[union-attr]
        audit = [dict(row) for row in connection.execute("SELECT * FROM audit").fetchall()]
        operations = [
            dict(row) for row in connection.execute("SELECT * FROM operations").fetchall()
        ]
        assert password not in json.dumps(audit)
        assert password not in json.dumps(operations)
        assert decrypt not in json.dumps(audit)
        assert decrypt not in json.dumps(operations)


@pytest.mark.anyio
async def test_read_credential_sends_decrypt_password_only_in_get_body(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER) as kit:
        kit.fake.seed(
            "credentials",
            credential_id=1,
            credential_name="Read fixture",
            credential_client_id=0,
            credential_password="x",
            credential_otp_secret="y",
        )
        await kit.call("list_credentials")
        request = next(
            req for req in kit.fake.requests if req["path"] == ReadEndpoint.CREDENTIALS.value
        )
        assert request["method"] == "GET"
        assert request["body"] == {"api_key_decrypt_password": kit.fake.decrypt_password}
        assert "api_key_decrypt_password" not in request["params"]


@pytest.mark.anyio
async def test_wrong_decrypt_password_never_appears_in_result_error_or_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "FAKE-WRONG-DECRYPT-SECRET"
    async with ToolKit(tmp_path, role=Role.READER, decrypt_password=secret) as kit:
        result = await kit.call("list_credentials")
        rendered = json.dumps(result.model_dump())
        assert result.error and result.error.code is ErrorCode.UPSTREAM_REJECTED
        assert secret not in rendered
        assert secret not in str(result.error)
        assert secret not in caplog.text


@pytest.mark.anyio
async def test_fake_credential_refusals_match_itflow_contract() -> None:
    from tests.fakes.itflow import FakeITFlow

    fake = FakeITFlow()
    transport = httpx.ASGITransport(app=fake.app)
    async with httpx.AsyncClient(base_url="http://127.0.0.1", transport=transport) as client:
        missing = await client.get(
            "/api/v1/credentials/read.php", headers={"X-API-Key": fake.api_key}
        )
        wrong = await client.request(
            "GET",
            "/api/v1/credentials/read.php",
            headers={"X-API-Key": fake.api_key},
            json={"api_key_decrypt_password": "wrong"},
        )
        long = await client.post(
            "/api/v1/credentials/create.php",
            headers={"X-API-Key": fake.api_key},
            json={
                "api_key_decrypt_password": fake.decrypt_password,
                "credential_name": "Long",
                "credential_password": "x" * 351,
            },
        )
    assert missing.content == b""
    assert wrong.json()["message"] == "api_key_decrypt_password is not the one set for this API key"
    assert long.json()["message"] == "credential_password is too long to store."
