from __future__ import annotations

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import Verification

_TOOLS = (
    "create_kb_article",
    "update_kb_article",
    "archive_kb_article",
    "unarchive_kb_article",
)


def _kb_arguments(tool: str, **overrides):
    args = {
        "operation_id": f"kb-{tool.replace('_', '-')}-case-0001",
    }
    if tool == "create_kb_article":
        args.update(kb_article_title="Test article", kb_article_markdown="Body")
    elif tool == "update_kb_article":
        args.update(kb_article_id=24, kb_article_markdown="Changed")
    else:
        args["kb_article_id"] = 24
    args.update(overrides)
    return args


@pytest.mark.anyio
async def test_global_kb_writes_use_verified_global_scope_and_reversible_archive(tmp_path):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        allowed_client_ids=(17,),
        allowed_tools=_TOOLS,
    ) as kit:
        created = await kit.call(
            "create_kb_article",
            operation_id="kb-create-global-0001",
            kb_article_title="Internal playbook",
            kb_article_summary="",
            kb_article_markdown="First draft",
            tags=["operations"],
        )
        assert created.ok and created.data, (
            created,
            kit.fake.requests,
            kit.fake.rows["kb_articles"],
        )
        assert created.verification is Verification.VERIFIED
        article_id = created.data["kb_article_id"]
        raw = kit.fake.rows["kb_articles"][0]
        assert raw["kb_article_visibility"] == "agents"
        assert raw["kb_article_published_at"] is None
        assert raw["kb_article_review_months"] == 12
        post = next(item for item in kit.fake.requests if item["method"] == "POST")
        assert post["path"] == "kb_articles/create.php"
        assert post["body"]["kb_article_title"] == "Internal playbook"
        assert "client_id" not in post["body"]
        await kit.reopen()
        replay = await kit.call(
            "create_kb_article",
            operation_id="kb-create-global-0001",
            kb_article_title="Internal playbook",
            kb_article_summary="",
            kb_article_markdown="First draft",
            tags=["operations"],
        )
        assert replay == created
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1

        updated = await kit.call(
            "update_kb_article",
            operation_id="kb-update-global-0001",
            kb_article_id=article_id,
            kb_article_markdown="Revised text",
        )
        assert updated.ok and updated.data
        assert updated.verification is Verification.VERIFIED
        assert kit.fake.rows["kb_articles"][0]["kb_article_markdown"] == "Revised text"

        archived = await kit.call(
            "archive_kb_article", operation_id="kb-archive-global-0001", kb_article_id=article_id
        )
        assert archived.ok and archived.verification is Verification.VERIFIED
        assert kit.fake.rows["kb_articles"][0]["kb_article_archived_at"]
        restored = await kit.call(
            "unarchive_kb_article",
            operation_id="kb-unarchive-global-0001",
            kb_article_id=article_id,
        )
        assert restored.ok and restored.verification is Verification.VERIFIED
        assert kit.fake.rows["kb_articles"][0]["kb_article_archived_at"] is None
        paths = [item["path"] for item in kit.fake.requests if item["method"] == "POST"]
        assert paths == [
            "kb_articles/create.php",
            "kb_articles/update.php",
            "kb_articles/archive.php",
            "kb_articles/unarchive.php",
        ]
        kit.allowed_tools = ()
        await kit.reopen()
        revoked = await kit.call(
            "unarchive_kb_article",
            operation_id="kb-unarchive-global-0001",
            kb_article_id=article_id,
        )
        assert not revoked.ok and revoked.error
        assert revoked.error.code is ErrorCode.FORBIDDEN
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 4


@pytest.mark.anyio
async def test_global_kb_writes_are_denied_without_explicit_tool_grant(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        denied = await kit.call(
            "create_kb_article",
            operation_id="kb-denied-global-0001",
            kb_article_title="No grant",
        )
        assert not denied.ok and denied.error
        assert denied.error.code in {ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND}
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
@pytest.mark.parametrize("tool", _TOOLS)
async def test_global_kb_mutations_require_explicit_tool_grant(tmp_path, tool):
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        allowed_tools=(tool,),
        denied_tools=(tool,),
    ) as kit:
        args = _kb_arguments(tool)
        denied = await kit.call(tool, **args)
        assert not denied.ok and denied.error
        assert denied.error.code is ErrorCode.FORBIDDEN
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "tool", ["update_kb_article", "archive_kb_article", "unarchive_kb_article"]
)
async def test_global_kb_mutations_reject_inaccessible_article_before_post(tmp_path, tool):
    async with ToolKit(tmp_path, role="orchestrator", allowed_tools=(tool,)) as kit:
        result = await kit.call(tool, **_kb_arguments(tool, kb_article_id=999))
        assert not result.ok and result.error
        assert result.error.code is ErrorCode.NOT_FOUND
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
@pytest.mark.parametrize("tool", ["archive_kb_article", "unarchive_kb_article"])
async def test_kb_archive_unknown_replay_reconciles_without_second_post(tmp_path, tool):
    async with ToolKit(
        tmp_path, role="orchestrator", allowed_tools=(tool,), admin_storage=True
    ) as kit:
        row = kit.fake.seed_kb_article(
            kb_article_id=24,
            kb_article_title="Reconcile archive",
            kb_article_markdown="Body",
            kb_article_visibility="agents",
            kb_article_archived_at=(
                "2026-12-01 00:00:00" if tool == "unarchive_kb_article" else None
            ),
        )
        args = _kb_arguments(tool, kb_article_id=row["kb_article_id"])
        kit.fake.inject_fault(
            "kb_articles/archive.php"
            if tool == "archive_kb_article"
            else "kb_articles/unarchive.php",
            "drop",
            after=True,
        )
        uncertain = await kit.call(tool, **args)
        assert not uncertain.ok and uncertain.error
        assert uncertain.error.code is ErrorCode.OUTCOME_UNKNOWN
        await kit.reopen()
        reconciled = await kit.call(tool, **args)
        assert reconciled.ok and reconciled.data, (reconciled, kit.fake.requests)
        assert reconciled.verification is Verification.VERIFIED
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("ignored", ["tags", "kb_article_client_ids"])
async def test_kb_update_does_not_claim_verification_for_ignored_fields(tmp_path, ignored):
    from tests.fakes.itflow import FakeITFlow

    fake = FakeITFlow(api_key_client_ids={17})
    row = fake.seed_kb_article(
        kb_article_id=24,
        kb_article_title="Article",
        kb_article_markdown="Before",
        kb_article_visibility="clients",
        kb_article_all_clients=False,
        kb_article_client_ids=[17, 18],
        kb_article_client_tag_ids=[],
        tags=["guide"],
        kb_article_archived_at=None,
    )
    fake.ignored_kb_update_fields.add(ignored)
    async with ToolKit(
        tmp_path, role="orchestrator", allowed_tools=("update_kb_article",), fake=fake
    ) as kit:
        result = await kit.call(
            "update_kb_article",
            operation_id=f"kb-ignore-{ignored}-0001",
            kb_article_id=row["kb_article_id"],
            kb_article_markdown="After",
            tags=["guide", "new"],
            kb_article_all_clients=True,
            kb_article_client_ids=[],
        )
        assert result.ok and result.data
        assert result.verification is Verification.PENDING
        assert result.warnings


@pytest.mark.anyio
async def test_kb_update_malformed_upstream_tag_shape_is_pending(tmp_path):
    from tests.fakes.itflow import FakeITFlow

    fake = FakeITFlow()
    row = fake.seed_kb_article(
        kb_article_id=24,
        kb_article_title="Article",
        kb_article_markdown="Before",
        kb_article_visibility="agents",
        tags=["guide"],
        kb_article_archived_at=None,
    )
    fake.malformed_kb_tags = True
    async with ToolKit(
        tmp_path, role="orchestrator", allowed_tools=("update_kb_article",), fake=fake
    ) as kit:
        result = await kit.call(
            "update_kb_article",
            operation_id="kb-malformed-tag-0001",
            kb_article_id=row["kb_article_id"],
            kb_article_markdown="After",
            tags=["guide"],
        )
        assert result.ok and result.data
        assert result.verification is Verification.PENDING
        assert result.warnings


@pytest.mark.anyio
async def test_global_kb_update_requires_readable_upstream_article(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator", allowed_tools=("update_kb_article",)) as kit:
        missing = await kit.call(
            "update_kb_article",
            operation_id="kb-missing-global-0001",
            kb_article_id=999,
            kb_article_title="Hidden title",
        )
        assert not missing.ok and missing.error
        assert missing.error.code is ErrorCode.NOT_FOUND
        assert not any(item["method"] == "POST" for item in kit.fake.requests)


@pytest.mark.anyio
async def test_kb_update_preserves_filtered_audience_and_reconciles_lost_response(tmp_path):
    from tests.fakes.itflow import FakeITFlow

    fake = FakeITFlow(api_key_client_ids={17})
    article = fake.seed_kb_article(
        kb_article_id=24,
        kb_article_title="Shared article",
        kb_article_summary="",
        kb_article_markdown="Before",
        kb_article_category_id=0,
        kb_article_review_months=12,
        kb_article_visibility="clients",
        kb_article_all_clients=False,
        kb_article_client_ids=[17, 18],
        kb_article_client_tag_ids=[],
        kb_article_published_at="2026-12-01 00:00:00",
        kb_article_archived_at=None,
    )
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        allowed_tools=("update_kb_article",),
        fake=fake,
    ) as kit:
        args = {
            "operation_id": "kb-update-unknown-0001",
            "kb_article_id": article["kb_article_id"],
            "kb_article_markdown": "After",
            "kb_article_client_ids": [17],
        }
        kit.fake.inject_fault("kb_articles/update.php", "drop", after=True)
        uncertain = await kit.call("update_kb_article", **args)
        assert not uncertain.ok and uncertain.error
        assert uncertain.error.code is ErrorCode.OUTCOME_UNKNOWN
        result = await kit.call("update_kb_article", **args)
        assert result.ok and result.data
        assert result.verification is Verification.VERIFIED
        assert kit.fake.rows["kb_articles"][0]["kb_article_client_ids"] == [17, 18]
        assert "kb_article_client_ids" not in result.data
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1


@pytest.mark.anyio
async def test_kb_create_unknown_is_never_posted_again(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator", allowed_tools=("create_kb_article",)) as kit:
        kit.fake.inject_fault("kb_articles/create.php", "drop", after=True)
        args = {
            "operation_id": "kb-create-unknown-0001",
            "kb_article_title": "Uncertain article",
            "kb_article_markdown": "No duplicate",
        }
        first = await kit.call("create_kb_article", **args)
        assert not first.ok and first.error
        assert first.error.code is ErrorCode.OUTCOME_UNKNOWN
        second = await kit.call("create_kb_article", **args)
        assert not second.ok and second.error
        assert second.error.code is ErrorCode.OUTCOME_UNKNOWN
        assert len([item for item in kit.fake.requests if item["method"] == "POST"]) == 1
