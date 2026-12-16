"""Per-credential metadata grants and local request workflow."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.models import Scope


@pytest.mark.anyio
async def test_credential_metadata_is_denied_by_default(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role="reader") as kit:
        kit.fake.seed(
            "credentials",
            credential_id=31,
            credential_name="Synthetic metadata",
            credential_client_id=17,
            credential_password="FAKE-PASSWORD",
            credential_otp_secret="FAKE-OTP",
        )
        result = await kit.call("list_credentials")
        assert result.ok
        assert result.data == {"items": []}


@pytest.mark.anyio
async def test_metadata_grant_intersects_credential_id_and_client_scope(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role="reader") as kit:
        identity = kit.app.identities.current()
        assert not kit.app.policy.allows(identity, Scope(client_id=17, credential_id=31))
        granted = identity.__class__(
            name=identity.name,
            role=identity.role,
            client_ids=identity.client_ids,
            project_ids=identity.project_ids,
            ticket_ids=identity.ticket_ids,
            allowed_credential_scopes=frozenset({(17, 31)}),
        )
        assert kit.app.policy.allows(granted, Scope(client_id=17, credential_id=31))
        assert not kit.app.policy.allows(granted, Scope(client_id=18, credential_id=31))
        assert not kit.app.policy.allows(granted, Scope(client_id=17, credential_id=32))


@pytest.mark.anyio
async def test_metadata_request_is_id_only_local_and_audited(tmp_path: Path) -> None:
    async with ToolKit(
        tmp_path, role="executor", admin_storage=True, credentials_enabled=False
    ) as kit:
        assert kit._database is not None
        before = sum(kit.fake.calls.values())
        result = await kit.call("request_credential_metadata_access", credential_id=31)
        assert result.ok
        assert result.data == {
            "request_id": 1,
            "credential_id": 31,
            "status": "pending",
        }
        assert sum(kit.fake.calls.values()) == before
        rows = await kit._database.admin_read(
            lambda db: db.execute(
                "SELECT identity_name,credential_id,status FROM credential_metadata_requests"
            ).fetchall()
        )
        assert [(row[0], row[1], row[2]) for row in rows] == [("executor", 31, "pending")]
        audit = await kit._database.admin_read(
            lambda db: db.execute(
                "SELECT action,detail_json FROM admin_audit "
                "WHERE action LIKE 'credential_metadata.%'"
            ).fetchall()
        )
        assert len(audit) == 1
        assert audit[0][0] == "credential_metadata.requested"
        assert '"credential_id":31' in audit[0][1]
        assert kit.admin_storage is not None
        assert not await kit.admin_storage.decide_credential_metadata_request(
            1, approve=True, actor="panel-admin", source="127.0.0.1"
        )
        assert await kit.admin_storage.refuse_credential_metadata_grant(
            1, actor="panel-admin", source="127.0.0.1"
        )
        requests = await kit.admin_storage.credential_metadata_requests()
        assert requests[0]["status"] == "pending"
        events = await kit._database.admin_read(
            lambda db: db.execute(
                "SELECT action FROM admin_audit WHERE action='credential_metadata.grant_refused'"
            ).fetchall()
        )
        assert [event[0] for event in events] == ["credential_metadata.grant_refused"]
        assert await kit.admin_storage.decide_credential_metadata_request(
            1, approve=False, actor="panel-admin", source="127.0.0.1"
        )


@pytest.mark.anyio
async def test_project_and_ticket_limited_identity_can_receive_local_request_receipt(
    tmp_path: Path,
) -> None:
    async with ToolKit(
        tmp_path,
        role="executor",
        scopes={"project_ids": [72], "ticket_ids": [702]},
        credentials_enabled=False,
    ) as kit:
        result = await kit.call("request_credential_metadata_access", credential_id=31)
        assert result.ok
        assert result.entity_type == "credential_metadata_request"
        assert result.data == {
            "request_id": 1,
            "credential_id": 31,
            "status": "pending",
        }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("role", "read_only", "allowed_tools"),
    [
        ("reader", False, None),
        ("executor", False, ()),
        ("executor", True, None),
    ],
)
async def test_denied_request_does_not_persist_request_row(
    tmp_path: Path,
    role: str,
    read_only: bool,
    allowed_tools: tuple[str, ...] | None,
) -> None:
    async with ToolKit(
        tmp_path,
        role=role,
        read_only=read_only,
        allowed_tools=allowed_tools,
        admin_storage=True,
        credentials_enabled=False,
    ) as kit:
        result = await kit.call("request_credential_metadata_access", credential_id=31)
        assert not result.ok
        assert kit._database is not None
        count = await kit._database.admin_read(
            lambda db: db.execute("SELECT count(*) FROM credential_metadata_requests").fetchone()[0]
        )
        assert count == 0


@pytest.mark.anyio
@pytest.mark.parametrize("credential_id", [True, 31.0, "31", 0])
async def test_request_requires_a_strict_positive_int_credential_id(
    tmp_path: Path, credential_id: object
) -> None:
    async with ToolKit(
        tmp_path, role="executor", admin_storage=True, credentials_enabled=False
    ) as kit:
        result = await kit.call("request_credential_metadata_access", credential_id=credential_id)
        assert not result.ok
        assert result.error is not None
        assert result.error.code.value == "invalid_input"
        assert kit._database is not None
        count = await kit._database.admin_read(
            lambda db: db.execute("SELECT count(*) FROM credential_metadata_requests").fetchone()[0]
        )
        assert count == 0
