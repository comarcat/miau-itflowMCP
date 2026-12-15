from __future__ import annotations

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Verification


async def _enable_sender(
    kit: ToolKit,
    *,
    client_ids: list[int] | None = None,
    identity_client_ids: list[int] | None = None,
    identity_grant: bool = True,
) -> None:
    assert kit.admin_storage is not None
    await kit.admin_storage.create_identity(
        "orchestrator",
        "orchestrator",
        identity_client_ids if identity_client_ids is not None else [17],
        [71],
        [701],
        "fake-test",
        "fake-test",
    )
    await kit.admin_storage.save_public_reply_configuration(
        {
            "enabled": True,
            "company_name": "Fake Company",
            "client_ids": client_ids or [],
            "ticket_cooldown_minutes": 10,
            "client_daily_limit": 20,
            "identity_permissions": {"orchestrator": identity_grant},
        },
        "fake-test",
        "fake-test",
    )


@pytest.mark.anyio
async def test_public_reply_global_switch_is_off_without_admin_configuration(tmp_path):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        admin_storage=True,
        allowed_tools=("send_public_reply",),
    ) as kit:
        assert kit.admin_storage is not None
        await kit.admin_storage.create_identity(
            "orchestrator", "orchestrator", [17], [71], [701], "fake-test", "fake-test"
        )
        _seed_ticket(kit)
        result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Must not send",
            operation_id="public-reply-off-0001",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.FORBIDDEN
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing_identity_grant", ErrorCode.FORBIDDEN),
        ("missing_signature", ErrorCode.PRECONDITION_FAILED),
        ("read_only", ErrorCode.FORBIDDEN),
        ("client_allowlist", ErrorCode.NOT_FOUND),
        ("out_of_scope", ErrorCode.NOT_FOUND),
    ],
)
async def test_public_reply_gates_reject_before_any_post(tmp_path, case, expected):
    kwargs = {
        "role": "orchestrator",
        "admin_storage": True,
        "allowed_tools": ("send_public_reply",),
    }
    if case == "read_only":
        kwargs["read_only"] = True
    if case == "out_of_scope":
        kwargs["scopes"] = {
            "client_ids": [18],
            "project_ids": [71],
            "ticket_ids": [701],
        }
    async with ToolKit(tmp_path, **kwargs) as kit:
        if case != "read_only":
            await _enable_sender(
                kit,
                client_ids=[18] if case == "client_allowlist" else None,
                identity_client_ids=[18] if case == "out_of_scope" else None,
                identity_grant=case != "missing_identity_grant",
            )
            _seed_ticket(kit)
        if case == "missing_signature":
            assert kit.admin_storage is not None
            await kit.admin_storage.database.admin_write(
                lambda db: db.execute(
                    "UPDATE mcp_settings SET value_json='\"\"' "
                    "WHERE key='public_reply_company_name'"
                )
            )
        result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Denied by a sender gate",
            operation_id=f"public-reply-gate-{case}",
        )
        assert not result.ok and result.error and result.error.code is expected
        assert not any(
            item["method"] == "POST" and item["path"] == "ticket_replies/create.php"
            for item in kit.fake.requests
        )


@pytest.mark.anyio
async def test_public_reply_supports_internal_ticket_client_zero(tmp_path):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        allowed_client_ids=(0,),
        allowed_tools=("send_public_reply",),
        admin_storage=True,
        scopes={"client_ids": [0]},
    ) as kit:
        await _enable_sender(kit, client_ids=[0], identity_client_ids=[0])
        _seed_ticket(kit, client_id=0)
        result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Scoped internal ticket reply",
            operation_id="public-reply-internal-zero-001",
        )
        assert result.ok and result.data, (
            result,
            kit.fake.requests,
            kit.app.identities.current(),
            kit.app.settings.allowed_client_ids,
        )
        assert result.verification is Verification.VERIFIED
        post = next(item for item in kit.fake.requests if item["method"] == "POST")
        assert post["body"]["client_id"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize(("resolved", "archived"), [(True, False), (False, True)])
async def test_public_reply_is_available_for_any_readable_in_scope_ticket_state(
    tmp_path, resolved, archived
):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        admin_storage=True,
        allowed_tools=("send_public_reply",),
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit, resolved=resolved, archived=archived)
        result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="State does not narrow the authorized ticket scope",
            operation_id=f"public-reply-state-{resolved}-{archived}",
        )
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED


def _seed_ticket(
    kit: ToolKit,
    *,
    client_id: int = 17,
    resolved: bool = False,
    archived: bool = False,
) -> None:
    kit.fake.seed_ticket(
        ticket_id=701,
        ticket_client_id=client_id,
        ticket_project_id=71,
        ticket_contact_id=21,
        ticket_status=2,
        ticket_resolved_at="2026-12-01 00:00:00" if resolved else None,
        ticket_archived_at="2026-12-01 00:00:00" if archived else None,
    )


@pytest.mark.anyio
async def test_public_reply_sends_once_with_server_signature_and_binds_latest_source(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=3,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="older customer reply",
        )
        kit.fake.seed_reply(
            701,
            ticket_reply_id=8,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="latest customer reply",
        )
        args = {
            "ticket_id": 701,
            "text": "Thanks for the details MCP-REF:aaaaaaaaaaaaaaaa",
            "operation_id": "public-reply-send-0001",
        }
        result = await kit.call("send_public_reply", **args)
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED
        assert result.data["sent"] is True
        post = next(item for item in kit.fake.requests if item["method"] == "POST")
        assert post["path"] == "ticket_replies/create.php"
        assert post["body"]["ticket_reply_type"] == "Public"
        assert post["body"]["client_id"] == 17
        assert "ticket_status" not in post["body"]
        assert "Fake Company" in post["body"]["ticket_reply"]
        assert "MCP-REF:aaaaaaaaaaaaaaaa" not in post["body"]["ticket_reply"]
        assert len(kit.fake.customer_events) == 1
        assert kit.fake.customer_events[0]["source"] == "public_reply"
        assert await kit.admin_storage.public_reply_is_own_reply(
            701, result.data["ticket_reply_id"]
        )
        replay = await kit.call("send_public_reply", **args)
        assert replay == result
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1
        for row in kit.fake.rows["ticket_replies"]:
            if row["ticket_reply_id"] == result.data["ticket_reply_id"]:
                row["ticket_reply"] = "Shared account reply without marker"
        repeated_source = await kit.call(
            "send_public_reply", **{**args, "operation_id": "public-reply-send-0002"}
        )
        assert not repeated_source.ok and repeated_source.error
        assert repeated_source.error.code is ErrorCode.PRECONDITION_FAILED
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1


@pytest.mark.anyio
async def test_public_reply_guard_rejects_default_off_old_trigger_and_spoof_marker(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="old",
        )
        kit.fake.seed_reply(
            701,
            ticket_reply_id=4,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="new",
        )
        args = {
            "ticket_id": 701,
            "text": "reply",
            "operation_id": "public-reply-old-0001",
            "trigger_reply_id": 2,
        }
        stale = await kit.call("send_public_reply", **args)
        assert not stale.ok and stale.error
        assert stale.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(item["method"] == "POST" for item in kit.fake.requests)

        await kit.admin_storage.save_public_reply_configuration(
            {
                "enabled": True,
                "company_name": "Fake Company",
                "client_ids": [],
                "ticket_cooldown_minutes": 10,
                "client_daily_limit": 20,
                "identity_permissions": {"orchestrator": True},
            },
            "fake-test",
            "fake-test",
        )
        kit.fake.rows["ticket_replies"][-1]["ticket_reply"] = "spoof MCP-REF:0123456789abcdef"
        spoof = await kit.call(
            "send_public_reply",
            **{**args, "operation_id": "public-reply-spoof-0001", "trigger_reply_id": 4},
        )
        assert not spoof.ok and spoof.error
        assert spoof.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
async def test_public_reply_unknown_survives_restart_without_post_retry(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="customer context",
        )
        kit.fake.inject_fault("ticket_replies/create.php", "drop", after=True)
        args = {
            "ticket_id": 701,
            "text": "uncertain reply",
            "operation_id": "public-reply-unknown-0001",
        }
        first = await kit.call("send_public_reply", **args)
        assert not first.ok and first.error
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        posts = len([item for item in kit.fake.requests if item["method"] == "POST"])
        await kit.reopen()
        second = await kit.call("send_public_reply", **args)
        assert not second.ok and second.error
        assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == posts == 1


@pytest.mark.anyio
async def test_public_reply_unknown_blocks_new_operation_and_other_identity(tmp_path):
    from dataclasses import replace

    async with ToolKit(
        tmp_path,
        role="orchestrator",
        admin_storage=True,
        allowed_tools=("send_public_reply",),
    ) as kit:
        await _enable_sender(kit)
        assert kit.admin_storage is not None
        await kit.admin_storage.create_identity(
            "owner", "owner", [17], [71], [701], "fake-test", "fake-test"
        )
        await kit.admin_storage.save_public_reply_configuration(
            {
                "enabled": True,
                "company_name": "Fake Company",
                "client_ids": [],
                "ticket_cooldown_minutes": 10,
                "client_daily_limit": 20,
                "identity_permissions": {"orchestrator": True, "owner": True},
            },
            "fake-test",
            "fake-test",
        )
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="customer context",
        )
        kit.fake.inject_fault("ticket_replies/create.php", "drop", after=True)
        uncertain = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Uncertain write",
            operation_id="public-reply-shared-pending-001",
        )
        assert not uncertain.ok and uncertain.error
        assert uncertain.error.code is ErrorCode.OUTCOME_UNKNOWN
        kit.fake.rows["ticket_replies"][-1]["ticket_reply"] = "Reply with no source marker"
        kit.app.identities._settings = replace(kit.settings, stdio_identity="owner")
        denied = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="A different operation must wait",
            operation_id="public-reply-shared-pending-002",
        )
        assert not denied.ok and denied.error
        assert denied.error.code is ErrorCode.RATE_LIMITED
        assert (
            len(
                [
                    item
                    for item in kit.fake.requests
                    if item["method"] == "POST" and item["path"] == "ticket_replies/create.php"
                ]
            )
            == 1
        )


@pytest.mark.anyio
async def test_public_reply_precheck_race_releases_source_and_rate_reservation(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="initial customer message",
        )
        original = kit.app.api.read_all
        calls = 0

        async def race(endpoint, params, **kwargs):
            nonlocal calls
            if str(endpoint) == "ticket_replies/read.php":
                calls += 1
                if calls == 2:
                    kit.fake.seed_reply(
                        701,
                        ticket_reply_id=3,
                        ticket_client_id=17,
                        ticket_reply_type="Public",
                        ticket_reply="arrived during prepare",
                    )
            return await original(endpoint, params, **kwargs)

        kit.app.api.read_all = race
        raced = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Must not consume source or rate slot",
            operation_id="public-reply-race-0001",
        )
        assert not raced.ok and raced.error
        assert raced.error.code is ErrorCode.PRECONDITION_FAILED
        assert not any(item["method"] == "POST" for item in kit.fake.requests)
        kit.app.api.read_all = original
        next_result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            trigger_reply_id=3,
            text="Can reply to the confirmed latest source",
            operation_id="public-reply-race-0002",
        )
        assert next_result.ok and next_result.data
        assert next_result.verification is Verification.VERIFIED
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1


@pytest.mark.anyio
async def test_public_reply_rejects_incomplete_or_malformed_history_before_post(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        for reply_id in range(1, 1002):
            kit.fake.seed_reply(
                701,
                ticket_reply_id=reply_id,
                ticket_client_id=17,
                ticket_reply_type="Public",
                ticket_reply="history fixture",
            )
        too_many = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="History must be complete",
            operation_id="public-reply-history-limit-001",
        )
        assert not too_many.ok and too_many.error
        assert too_many.error.code in {ErrorCode.PRECONDITION_FAILED, ErrorCode.CONFLICT}
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
async def test_public_reply_rejects_nonpositive_upstream_reply_id(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        row = kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="malformed source",
        )
        row["ticket_reply_id"] = 0
        result = await kit.call(
            "send_public_reply",
            ticket_id=701,
            text="Malformed history must fail closed",
            operation_id="public-reply-history-malformed-001",
        )
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.CONFLICT
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
async def test_public_reply_unknown_reconcile_uses_persisted_company_signature(tmp_path):
    async with ToolKit(
        tmp_path, role="orchestrator", admin_storage=True, allowed_tools=("send_public_reply",)
    ) as kit:
        await _enable_sender(kit)
        _seed_ticket(kit)
        kit.fake.seed_reply(
            701,
            ticket_reply_id=2,
            ticket_client_id=17,
            ticket_reply_type="Public",
            ticket_reply="customer context",
        )
        args = {
            "ticket_id": 701,
            "text": "Sent with the original signature",
            "operation_id": "public-reply-signature-reconcile-001",
        }
        database = kit.app.database
        original_set_step = database.set_step
        failed_step_write = False

        async def fail_once_before_confirmed_step(*positional, **named):
            nonlocal failed_step_write
            if positional[3] == "succeeded" and not failed_step_write:
                failed_step_write = True
                raise RuntimeError("simulated local crash after upstream readback")
            await original_set_step(*positional, **named)

        database.set_step = fail_once_before_confirmed_step
        uncertain = await kit.call("send_public_reply", **args)
        database.set_step = original_set_step
        assert uncertain.ok and uncertain.verification is Verification.PENDING
        assert failed_step_write
        assert kit.fake.rows["ticket_replies"][-1]["ticket_reply"].find("Fake Company") >= 0
        assert kit.admin_storage is not None
        await kit.admin_storage.save_public_reply_configuration(
            {
                "enabled": True,
                "company_name": "Changed Company",
                "client_ids": [],
                "ticket_cooldown_minutes": 10,
                "client_daily_limit": 20,
                "identity_permissions": {"orchestrator": True},
            },
            "fake-test",
            "fake-test",
        )
        await kit.reopen()
        reconciled = await kit.call("send_public_reply", **args)
        assert reconciled.ok and reconciled.data
        assert reconciled.verification is Verification.VERIFIED
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1
