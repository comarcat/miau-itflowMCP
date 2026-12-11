from __future__ import annotations

import secrets
from typing import Any

import pytest
from tests.toolkit import MutationCase, ReadCase, Refusal, ToolKit
from tests.toolkit.checks import run_mutation_suite, run_read_suite

from miautrix_itflow_mcp.entities import Document
from miautrix_itflow_mcp.errors import ErrorCode


def _operation() -> str:
    return "documents-" + secrets.token_hex(8)


@pytest.fixture
async def kit(tmp_path: Any):
    scopes = {"client_ids": [0, 17], "project_ids": [71], "ticket_ids": [701]}
    async with ToolKit(tmp_path, role="orchestrator", scopes=scopes) as stack:
        yield stack


def _create_case(kit: ToolKit) -> MutationCase:
    name = "Synthetic internal document"
    return MutationCase(
        "create_document",
        {
            "name": name,
            "markdown": "# Fixture\n\nInternal content.",
            "client_id": 0,
            "operation_id": _operation(),
        },
        1,
        lambda _fake: None,
        lambda fake, _seed: sum(
            1 for row in fake.rows["documents"] if row.get("document_name") == name
        ),
        step_endpoints=("documents/create.php",),
        kit=kit,
        refusals=(
            Refusal(
                "client_visible",
                ErrorCode.UNSUPPORTED,
                {"client_id": 17},
                requests=0,
            ),
            Refusal(
                "remote_image",
                ErrorCode.INVALID_INPUT,
                {"markdown": "![remote](https://outside.invalid/image.png)"},
                requests=0,
            ),
        ),
        body_keys=(
            frozenset({"document_name", "document_description", "document_markdown", "client_id"}),
        ),
        client_id=0,
        ref_steps=(0,),
        mismatch_arguments={"name": "Different operation payload"},
        declared_fields=set(Document.model_fields),
        not_applicable={
            "scope_checks": "A create has no existing target entity whose scope can be read.",
            "satisfied_arguments": (
                "A new operation intentionally creates another document; same-id replay is tested."
            ),
            "coerced_arguments": (
                "Accepted inputs are normalized before POST; "
                "no remaining create field is silently coerced."
            ),
            "hidden_states": ("Creation has no existing hidden entity or state-dependent refusal."),
        },
    )


def _update_case(kit: ToolKit) -> MutationCase:
    def seed(fake: Any) -> dict[str, Any]:
        document = fake.seed_document(
            document_id=501,
            document_name="Original internal document",
            document_description="Original description",
            document_client_id=0,
            document_markdown="Original Markdown",
            document_updated_at="2026-12-01 10:00:00",
        )
        fake.seed_document(
            document_id=502,
            document_name="Hidden client document",
            document_description="hidden scope marker",
            document_client_id=18,
            document_markdown="Hidden customer content",
        )
        return document

    def seed_client_document(fake: Any, _seeded: Any) -> None:
        fake.seed_document(
            document_id=503,
            document_name="Visible customer document",
            document_description="",
            document_client_id=17,
            document_markdown="Customer portal content",
        )

    name = "Updated internal document"
    return MutationCase(
        "update_document",
        {
            "document_id": 501,
            "client_id": 0,
            "name": name,
            "operation_id": _operation(),
        },
        1,
        seed,
        lambda fake, _seeded: sum(
            row.get("document_id") == 501 and row.get("document_name") == name
            for row in fake.rows["documents"]
        ),
        step_endpoints=("documents/update.php",),
        kit=kit,
        scope_checks=(("document_id", 99999, 502),),
        spoof_arguments={"client_id": 18},
        refusals=(
            Refusal(
                "no_fields",
                ErrorCode.INVALID_INPUT,
                {"name": None, "markdown": None, "description": None},
                requests=0,
            ),
            Refusal(
                "only_expected_updated_at",
                ErrorCode.INVALID_INPUT,
                {
                    "name": None,
                    "markdown": None,
                    "description": None,
                    "expected_updated_at": "2026-12-01 10:00:00",
                },
                requests=0,
            ),
            Refusal(
                "stale_timestamp",
                ErrorCode.CONFLICT,
                {"expected_updated_at": "1999-01-01 00:00:00"},
            ),
            Refusal(
                "client_visible",
                ErrorCode.UNSUPPORTED,
                {"document_id": 503, "client_id": 17},
                seed=seed_client_document,
            ),
        ),
        body_keys=(frozenset({"document_id", "client_id", "document_name"}),),
        client_id=0,
        satisfied_arguments={"expected_updated_at": None},
        unsatisfied_arguments={
            "name": "Second internal document name",
            "expected_updated_at": None,
        },
        unsatisfied_body_keys=frozenset({"document_id", "client_id", "document_name"}),
        mismatch_arguments={"name": "Different operation payload"},
        declared_fields=set(Document.model_fields),
        is_update=True,
        not_applicable={
            "ref_steps": (
                "Updates do not create entities; retry reconciliation compares stored fields."
            ),
            "coerced_arguments": (
                "Accepted names are normalized before POST; "
                "no remaining update field is silently coerced."
            ),
            "hidden_states": (
                "Documents have no workflow states; "
                "the client-visible refusal is tested explicitly."
            ),
        },
    )


def _document_read_case(kit: ToolKit) -> ReadCase:
    def visible(fake: Any) -> dict[str, Any]:
        return fake.seed_document(
            document_id=7901,
            document_name="Visible kit-shared-marker document",
            document_description="Visible description",
            document_client_id=17,
            document_markdown="Visible kit-shared-marker content",
        )

    def hidden(fake: Any) -> dict[str, Any]:
        return fake.seed_document(
            document_id=7902,
            document_name="Hidden kit-shared-marker document",
            document_description="HIDDEN-DOC-DESCRIPTION-MARKER",
            document_client_id=18,
            document_markdown="HIDDEN-DOC-CONTENT-MARKER",
        )

    return ReadCase(
        "list_documents",
        {"search": "kit-shared-marker"},
        visible,
        hidden,
        lambda _fake, row: row["document_id"] == 7901,
        set(Document.model_fields),
        hidden_arguments={"document_id": 7902},
        missing_arguments={"document_id": 7999},
        spoof_arguments={"client_id": 17},
        privacy_markers=(
            "Hidden kit-shared-marker document",
            "HIDDEN-DOC-DESCRIPTION-MARKER",
            "HIDDEN-DOC-CONTENT-MARKER",
        ),
        not_applicable={"embedded_seed": "A document has no embedded scoped child entities."},
        kit=kit,
    )


@pytest.mark.anyio
async def test_A08_create_internal_document_through_runner(kit: ToolKit) -> None:
    await run_mutation_suite(_create_case(kit))


@pytest.mark.anyio
async def test_update_document_through_runner_suite(kit: ToolKit) -> None:
    await run_mutation_suite(_update_case(kit))


@pytest.mark.anyio
async def test_document_read_through_runner_suite(kit: ToolKit) -> None:
    await run_read_suite(_document_read_case(kit))


@pytest.mark.anyio
async def test_list_hides_text_and_single_read_returns_only_safe_text(kit: ToolKit) -> None:
    created = await kit.call(
        "create_document",
        name="Quarterly notes",
        markdown="# Summary\n\nInternal words.",
        operation_id=_operation(),
        client_id=0,
    )
    assert created.ok and created.entity_id
    listed = await kit.call("list_documents", client_id=0, search="Quarterly")
    assert listed.ok and listed.data
    row = listed.data["items"][0]
    assert "document_text" not in row
    assert "document_content" not in row
    detailed = await kit.call("list_documents", client_id=0, document_id=created.entity_id)
    assert detailed.ok and detailed.data
    assert detailed.data["document_text"] == "# Summary\n\nInternal words."
    assert "document_content" not in detailed.data
    assert "document_content_raw" not in detailed.data


@pytest.mark.anyio
async def test_create_rejects_customer_visible_document_before_any_request(kit: ToolKit) -> None:
    before = len(kit.fake.requests)
    result = await kit.call(
        "create_document",
        name="Customer portal fixture",
        markdown="Visible to the customer",
        client_id=17,
        operation_id=_operation(),
    )
    assert not result.ok and result.error and result.error.code is ErrorCode.UNSUPPORTED
    assert len(kit.fake.requests) == before
    assert kit.fake.customer_events == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "markdown",
    [
        "![remote](https://outside.invalid/image.png)",
        '<img src="https://outside.invalid/pixel.png">',
        '<a href="javascript:alert(1)">click</a>',
        "![data](data:image/png;base64,AAAA)",
    ],
)
async def test_A18_refuses_active_or_remote_loading_markdown(kit: ToolKit, markdown: str) -> None:
    before = len(kit.fake.requests)
    result = await kit.call(
        "create_document",
        name="Unsafe syntax fixture",
        markdown=markdown,
        operation_id=_operation(),
    )
    assert not result.ok and result.error and result.error.code is ErrorCode.INVALID_INPUT
    assert len(kit.fake.requests) == before


@pytest.mark.anyio
async def test_update_preserves_mcp_refs_and_noop_does_not_create_version(kit: ToolKit) -> None:
    created = await kit.call(
        "create_document",
        name="Version fixture",
        description="Initial description",
        markdown="Initial Markdown",
        operation_id=_operation(),
    )
    assert created.ok and created.entity_id
    initial = kit.fake.rows["documents"][0]
    previous_description = initial["document_description"]
    before_posts = len([r for r in kit.fake.requests if r["method"] == "POST"])
    no_op = await kit.call(
        "update_document",
        document_id=created.entity_id,
        client_id=0,
        name="Version fixture",
        markdown="Initial Markdown",
        operation_id=_operation(),
    )
    assert no_op.ok and no_op.verification.value == "not_applicable"
    assert len([r for r in kit.fake.requests if r["method"] == "POST"]) == before_posts
    assert len(initial.get("document_versions", [])) == 0

    updated = await kit.call(
        "update_document",
        document_id=created.entity_id,
        client_id=0,
        description="Replacement description",
        expected_updated_at=initial["document_updated_at"],
        operation_id=_operation(),
    )
    assert updated.ok
    current = kit.fake.rows["documents"][0]
    assert "Replacement description" in current["document_description"]
    assert "MCP-REF:" in current["document_description"]
    assert "MCP-REF:" in previous_description
    assert len(current["document_versions"]) == 1
    assert kit.fake.customer_events == []


@pytest.mark.anyio
async def test_markdown_update_normalizes_newlines_and_stale_timestamp_posts_nothing(
    kit: ToolKit,
) -> None:
    created = await kit.call(
        "create_document",
        name="Markdown update fixture",
        markdown="Old text",
        operation_id=_operation(),
    )
    assert created.ok and created.entity_id
    stale_before = len([r for r in kit.fake.requests if r["method"] == "POST"])
    stale = await kit.call(
        "update_document",
        document_id=created.entity_id,
        client_id=0,
        markdown="New text",
        expected_updated_at="1999-01-01 00:00:00",
        operation_id=_operation(),
    )
    assert not stale.ok and stale.error and stale.error.code is ErrorCode.CONFLICT
    assert len([r for r in kit.fake.requests if r["method"] == "POST"]) == stale_before

    updated = await kit.call(
        "update_document",
        document_id=created.entity_id,
        client_id=0,
        markdown="# New text\r\n\r\nLine two",
        operation_id=_operation(),
    )
    assert updated.ok and updated.data
    assert updated.data["document_text"] == "# New text\n\nLine two"


@pytest.mark.anyio
async def test_markdown_verify_marks_silent_non_update_pending(
    kit: ToolKit, monkeypatch: Any
) -> None:
    created = await kit.call(
        "create_document",
        name="Verify fixture",
        markdown="Original Markdown",
        operation_id=_operation(),
    )
    assert created.ok and created.entity_id

    def report_success_without_changing_row(_body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        return kit.fake._updated(), 200

    monkeypatch.setattr(kit.fake, "_documents_update", report_success_without_changing_row)
    result = await kit.call(
        "update_document",
        document_id=created.entity_id,
        client_id=0,
        markdown="Requested Markdown",
        operation_id=_operation(),
    )
    assert result.ok
    assert result.verification.value == "pending"
    assert result.warnings == ("document_markdown: ITFlow stored a different value.",)


@pytest.mark.anyio
async def test_create_returns_safe_warning_when_itflow_changes_a_field(
    kit: ToolKit, monkeypatch: Any
) -> None:
    create = kit.fake._documents_create

    def create_with_normalized_name(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        response, status = create(body)
        if status == 200:
            kit.fake.rows["documents"][-1]["document_name"] = "ITFlow normalized fixture"
        return response, status

    monkeypatch.setattr(kit.fake, "_documents_create", create_with_normalized_name)
    operation_id = _operation()
    result = await kit.call(
        "create_document",
        name="Requested fixture",
        markdown="Private fixture value",
        operation_id=operation_id,
    )
    assert result.ok and result.data
    assert result.verification.value == "pending"
    assert result.warnings == ("document_name: ITFlow stored a different value.",)
    assert result.data["document_name"] == "ITFlow normalized fixture"
    assert "Private fixture value" not in " ".join(result.warnings)

    posts_before_replay = sum(request["method"] == "POST" for request in kit.fake.requests)
    replay = await kit.call(
        "create_document",
        name="Requested fixture",
        markdown="Private fixture value",
        operation_id=operation_id,
    )
    assert replay.model_dump() == result.model_dump()
    assert sum(request["method"] == "POST" for request in kit.fake.requests) == posts_before_replay


@pytest.mark.anyio
async def test_create_reconciles_by_ref_when_itflow_changed_the_name(
    kit: ToolKit, monkeypatch: Any
) -> None:
    create = kit.fake._documents_create

    def create_with_normalized_name(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        response, status = create(body)
        if status == 200:
            kit.fake.rows["documents"][-1]["document_name"] = "ITFlow normalized fixture"
        return response, status

    monkeypatch.setattr(kit.fake, "_documents_create", create_with_normalized_name)
    kit.fake.inject_fault("documents/create.php", "drop", after=True)
    operation_id = _operation()
    arguments = {
        "name": "Requested fixture",
        "markdown": "Private fixture value",
        "operation_id": operation_id,
    }
    first = await kit.call("create_document", **arguments)
    assert not first.ok and first.error and first.error.code is ErrorCode.OUTCOME_UNKNOWN
    second = await kit.call("create_document", **arguments)
    assert second.ok and second.data
    assert second.verification.value == "pending"
    assert second.warnings == ("document_name: ITFlow stored a different value.",)
    assert sum(request["method"] == "POST" for request in kit.fake.requests) == 1


@pytest.mark.anyio
async def test_client_visible_document_update_is_unsupported_and_scope_mismatch_is_hidden(
    kit: ToolKit,
) -> None:
    client_doc = kit.fake.seed_document(
        document_id=88,
        document_name="Synthetic portal doc",
        document_client_id=17,
        document_markdown="Customer data fixture",
        document_description="private marker",
    )
    before = len([r for r in kit.fake.requests if r["method"] == "POST"])
    denied = await kit.call(
        "update_document",
        document_id=88,
        client_id=17,
        name="Changed",
        operation_id=_operation(),
    )
    assert not denied.ok and denied.error and denied.error.code is ErrorCode.UNSUPPORTED
    assert len([r for r in kit.fake.requests if r["method"] == "POST"]) == before
    mismatch = await kit.call(
        "update_document",
        document_id=88,
        client_id=0,
        name="Changed",
        operation_id=_operation(),
    )
    assert not mismatch.ok and mismatch.error and mismatch.error.code is ErrorCode.NOT_FOUND
    assert client_doc["document_id"] == 88


@pytest.mark.anyio
async def test_out_of_scope_client_document_is_not_identified_as_unsupported(tmp_path: Any) -> None:
    async with ToolKit(
        tmp_path,
        role="orchestrator",
        scopes={"client_ids": [0], "project_ids": [71], "ticket_ids": [701]},
    ) as kit:
        kit.fake.seed_document(
            document_id=89,
            document_name="Hidden portal doc",
            document_client_id=17,
            document_markdown="Hidden content marker",
        )
        before = len([request for request in kit.fake.requests if request["method"] == "POST"])
        result = await kit.call(
            "update_document",
            document_id=89,
            client_id=17,
            name="Changed",
            operation_id=_operation(),
        )
        after = len([request for request in kit.fake.requests if request["method"] == "POST"])
        assert not result.ok and result.error and result.error.code is ErrorCode.NOT_FOUND
        assert result.error.message == "The requested entity was not found."
        assert after == before
        assert "Hidden content marker" not in result.model_dump_json()


@pytest.mark.anyio
async def test_search_filters_by_text_but_never_returns_hidden_client_rows(kit: ToolKit) -> None:
    kit.fake.seed_document(
        document_id=12,
        document_name="Visible guide",
        document_client_id=0,
        document_markdown="needle-visible",
    )
    kit.fake.seed_document(
        document_id=13,
        document_name="Hidden guide",
        document_client_id=18,
        document_markdown="needle-secret-marker",
    )
    result = await kit.call("list_documents", search="needle")
    assert result.ok and result.data
    assert [row["document_id"] for row in result.data["items"]] == [12]
    assert "needle-secret-marker" not in result.model_dump_json()
    assert kit.fake.api_key not in result.model_dump_json()
