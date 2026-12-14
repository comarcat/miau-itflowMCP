"""1.9 step 1: contacts, assets and software, and the columns that must never come back.

These three listings are the cheapest part of 1.9 and the easiest to get dangerously
wrong, because ITFlow's own read endpoints are ``SELECT *``. Three of the columns they
return are secrets or near-secrets:

* ``software_key`` is a licence key,
* ``contact_pin`` is a portal credential,
* every ``*_notes`` column is free operator text, which is where a password ends up.

The defence is that ``entities.py`` declares a field list instead of passing rows
through, so the tests below seed those columns deliberately and assert they do not come
back. A test that only checked the happy fields would pass on a passthrough model.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.toolkit import ToolKit

from miautrix_itflow_mcp.errors import ErrorCode
from miautrix_itflow_mcp.models import MUTATIONS, Role, ToolName

pytestmark = pytest.mark.anyio

_READS = (ToolName.LIST_CONTACTS, ToolName.LIST_ASSETS, ToolName.LIST_SOFTWARE)


def test_none_of_the_three_is_a_mutation() -> None:
    """They are reads, which is why every role gets them without an entry anywhere."""
    assert MUTATIONS.isdisjoint(_READS)


def test_no_write_endpoint_exists_for_any_of_them() -> None:
    from miautrix_itflow_mcp.endpoints import WriteEndpoint

    paths = {endpoint.value for endpoint in WriteEndpoint}
    assert not any(path.startswith(("contacts/", "assets/", "software/")) for path in paths), (
        "1.9 step 1 is read-only; a write endpoint appeared"
    )


# ------------------------------------------------------------------- what comes back


async def test_contacts_are_listed_with_their_role_flags(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_contact(
            17,
            name="Ada Fictional",
            contact_title="Head of IT",
            contact_email="ada@example.invalid",
            contact_technical=1,
            contact_primary=1,
            contact_ticket_emails=1,
        )

        result = await kit.call("list_contacts", client_id=17)
        assert result.ok, result.error
        items = result.data["items"]
        assert len(items) == 1
        assert items[0]["contact_name"] == "Ada Fictional"
        assert items[0]["contact_technical"] is True
        assert items[0]["contact_ticket_emails"] is True


async def test_a_contact_pin_and_notes_never_come_back(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_contact(
            17,
            name="Ada Fictional",
            contact_pin="4821",
            contact_notes="Door code 9931, and her password is in the drawer",
            contact_photo="/uploads/clients/17/ada.jpg",
        )

        result = await kit.call("list_contacts", client_id=17)
        assert result.ok, result.error
        row = result.data["items"][0]
        assert "contact_pin" not in row
        assert "contact_notes" not in row
        assert "contact_photo" not in row
        assert "4821" not in str(result.data)
        assert "drawer" not in str(result.data)


async def test_a_software_licence_key_never_comes_back(tmp_path: Path) -> None:
    """The single most important assertion in this file."""
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_software(
            software_client_id=17,
            software_name="Fictional Suite",
            software_version="11.2",
            software_key="AAAAA-BBBBB-CCCCC-DDDDD",
            software_notes="Bought with the company card ending 4242",
            software_seats=25,
        )

        result = await kit.call("list_software", client_id=17)
        assert result.ok, result.error
        row = result.data["items"][0]
        assert row["software_name"] == "Fictional Suite"
        assert row["software_seats"] == 25
        assert "software_key" not in row
        assert "software_notes" not in row
        assert "AAAAA" not in str(result.data)
        assert "4242" not in str(result.data)


async def test_asset_notes_never_come_back(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_asset(
            asset_client_id=17,
            asset_name="FICT-SRV-01",
            asset_type="Server",
            asset_serial="SN-0001",
            asset_notes="root password is hunter2",
        )

        result = await kit.call("list_assets", client_id=17)
        assert result.ok, result.error
        row = result.data["items"][0]
        assert row["asset_name"] == "FICT-SRV-01"
        assert row["asset_serial"] == "SN-0001"
        assert "asset_notes" not in row
        assert "hunter2" not in str(result.data)


# ------------------------------------------------------------------------- scope


async def test_another_clients_rows_are_not_returned(tmp_path: Path) -> None:
    """The runner filters the listing; the tool never filters, so this proves the wiring."""
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_contact(17, name="Mine")
        kit.fake.seed_contact(18, name="Not mine")
        kit.fake.seed_asset(asset_client_id=17, asset_name="Mine")
        kit.fake.seed_asset(asset_client_id=18, asset_name="Not mine")
        kit.fake.seed_software(software_client_id=17, software_name="Mine")
        kit.fake.seed_software(software_client_id=18, software_name="Not mine")

        for tool, field in (
            ("list_contacts", "contact_name"),
            ("list_assets", "asset_name"),
            ("list_software", "software_name"),
        ):
            result = await kit.call(tool)
            assert result.ok, (tool, result.error)
            names = {item[field] for item in result.data["items"]}
            assert names == {"Mine"}, tool


async def test_reading_one_row_outside_scope_is_not_found(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        hidden = kit.fake.seed_contact(18, name="Hidden")

        result = await kit.call("list_contacts", contact_id=int(hidden["contact_id"]))
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.NOT_FOUND


async def test_a_hidden_row_answers_exactly_like_a_missing_one(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        hidden = kit.fake.seed_contact(18, name="Hidden")

        hidden_result = (await kit.call("list_contacts", contact_id=int(hidden["contact_id"]))).data
        missing_result = (await kit.call("list_contacts", contact_id=999)).data
        assert hidden_result == missing_result


# ------------------------------------------------------------------- search, archive


async def test_search_matches_the_fields_the_description_promises(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_asset(asset_client_id=17, asset_name="FICT-SRV-01", asset_make="Dell")
        kit.fake.seed_asset(asset_client_id=17, asset_name="FICT-LAP-09", asset_make="Lenovo")

        by_make = await kit.call("list_assets", client_id=17, search="lenovo")
        assert [item["asset_name"] for item in by_make.data["items"]] == ["FICT-LAP-09"]

        by_name = await kit.call("list_assets", client_id=17, search="SRV")
        assert [item["asset_name"] for item in by_name.data["items"]] == ["FICT-SRV-01"]


async def test_archived_rows_are_hidden_until_asked_for(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_asset(asset_client_id=17, asset_name="Live")
        kit.fake.seed_asset(
            asset_client_id=17, asset_name="Retired", asset_archived_at="2026-01-01 00:00:00"
        )

        default = await kit.call("list_assets", client_id=17)
        assert {item["asset_name"] for item in default.data["items"]} == {"Live"}

        including = await kit.call("list_assets", client_id=17, include_archived=True)
        assert {item["asset_name"] for item in including.data["items"]} == {"Live", "Retired"}


async def test_unknown_arguments_are_refused(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        result = await kit.call("list_contacts", client_id=17, contact_pin="4821")
        assert not result.ok
        assert result.error is not None
        assert result.error.code is ErrorCode.INVALID_INPUT


# ------------------------------------------------- knowledge base and classification


async def test_internal_knowledge_is_scoped_to_client_zero(tmp_path: Path) -> None:
    """An article belongs to no client, so reading it with none means internal."""
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [0, 17]}) as kit:
        kit.fake.seed_kb_article(
            kb_article_title="Runbook: restart the widget",
            kb_article_visibility="agents",
            kb_article_markdown="Step one. Step two.",
        )

        result = await kit.call("list_kb_articles")
        assert result.ok, result.error
        titles = [item["kb_article_title"] for item in result.data["items"]]
        assert titles == ["Runbook: restart the widget"]


async def test_an_identity_without_internal_scope_sees_no_internal_knowledge(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_kb_article(kb_article_title="Internal only", kb_article_visibility="agents")

        result = await kit.call("list_kb_articles")
        assert result.ok, result.error
        assert result.data["items"] == []


async def test_reading_for_a_client_returns_only_what_that_client_may_see(
    tmp_path: Path,
) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [0, 17]}) as kit:
        kit.fake.seed_kb_article(
            kb_article_title="Shared with 17",
            kb_article_visibility="clients",
            kb_article_published_at="2026-01-01 00:00:00",
            kb_article_client_ids=[17],
        )
        kit.fake.seed_kb_article(
            kb_article_title="Shared with 18",
            kb_article_visibility="clients",
            kb_article_published_at="2026-01-01 00:00:00",
            kb_article_client_ids=[18],
        )
        kit.fake.seed_kb_article(kb_article_title="Agents only", kb_article_visibility="agents")

        result = await kit.call("list_kb_articles", client_id=17)
        assert result.ok, result.error
        titles = {item["kb_article_title"] for item in result.data["items"]}
        assert titles == {"Shared with 17"}


async def test_the_full_article_text_comes_only_with_an_id(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [0]}) as kit:
        article = kit.fake.seed_kb_article(
            kb_article_title="Long one",
            kb_article_visibility="agents",
            kb_article_markdown="The whole procedure, at length.",
        )

        listing = await kit.call("list_kb_articles")
        assert "kb_article_text" not in listing.data["items"][0]

        single = await kit.call("list_kb_articles", kb_article_id=int(article["kb_article_id"]))
        assert single.ok, single.error
        assert single.data["kb_article_text"] == "The whole procedure, at length."
        # A public help-centre address is a customer-facing link and never comes back.
        assert "kb_article_public_url" not in single.data


async def test_categories_are_reference_data_without_usage_counts(tmp_path: Path) -> None:
    """The one listing with no client scope, so the counts must not be in it."""
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_category(
            category_name="Hardware",
            category_type="Ticket",
            category_color="#ff0000",
            category_used=42,
            category_used_by={"tickets": 42},
        )

        result = await kit.call("list_categories", kind="Ticket")
        assert result.ok, result.error
        row = result.data["items"][0]
        assert row["category_name"] == "Hardware"
        assert row["category_color"] == "#ff0000"
        assert "category_used" not in row
        assert "category_used_by" not in row
        assert "42" not in str(result.data)


async def test_categories_are_the_only_unscoped_read_besides_health(tmp_path: Path) -> None:
    from miautrix_itflow_mcp.models import UNSCOPED_READS

    assert {ToolName.ITFLOW_HEALTH, ToolName.LIST_CATEGORIES} == UNSCOPED_READS


async def test_a_category_kind_narrows_the_listing(tmp_path: Path) -> None:
    async with ToolKit(tmp_path, role=Role.READER, scopes={"client_ids": [17]}) as kit:
        kit.fake.seed_category(category_name="Hardware", category_type="Ticket")
        kit.fake.seed_category(category_name="How-to", category_type="kb")

        tickets = await kit.call("list_categories", kind="Ticket")
        assert [row["category_name"] for row in tickets.data["items"]] == ["Hardware"]

        every = await kit.call("list_categories")
        assert len(every.data["items"]) == 2
