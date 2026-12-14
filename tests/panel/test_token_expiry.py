"""I06: a bearer token has a deadline, and "never" is a decision somebody had to make.

Before 1.7 a token issued once authenticated forever. The owner set the shape of the fix:
ninety days by default, any other term the operator chooses, and a "never expires" option
behind a security warning that has to be confirmed or cancelled.

These tests cover the three layers that have to agree on what a term means: the request
parser, the storage that writes the deadline, and the authenticator that enforces it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import (
    DEFAULT_TOKEN_DAYS,
    MAX_TOKEN_DAYS,
    expiry_from_days,
)
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.identity import identity_has_expired
from miautrix_itflow_mcp.models import Identity, Role
from miautrix_itflow_mcp.panel import _expiry_days

from .test_identity_lifecycle import _create, _identity, _login, _panel

pytestmark = pytest.mark.anyio


def _identity_with(expires_at: str | None) -> Identity:
    return Identity(
        name="probe", role=Role.READER, client_ids=frozenset({0}), expires_at=expires_at
    )


# ---------------------------------------------------------------- the owner's default


def test_the_default_term_is_ninety_days() -> None:
    """The number the owner chose, asserted where a refactor would notice."""
    assert DEFAULT_TOKEN_DAYS == 90


def test_expiry_from_days_turns_a_term_into_an_instant() -> None:
    before = datetime.now(UTC)
    stored = expiry_from_days(90)
    assert stored is not None
    deadline = datetime.fromisoformat(stored)
    assert timedelta(days=89, hours=23) < deadline - before < timedelta(days=90, minutes=1)


def test_expiry_from_days_none_means_never() -> None:
    assert expiry_from_days(None) is None


# ------------------------------------------------------------------- the request parser


def test_an_absent_field_means_the_default_term() -> None:
    assert _expiry_days({}) == DEFAULT_TOKEN_DAYS
    assert _expiry_days({"expires_in_days": None}) == DEFAULT_TOKEN_DAYS


def test_a_number_means_that_many_days() -> None:
    assert _expiry_days({"expires_in_days": 7}) == 7
    assert _expiry_days({"expires_in_days": MAX_TOKEN_DAYS}) == MAX_TOKEN_DAYS


def test_never_expires_is_the_only_way_to_ask_for_no_deadline() -> None:
    """Nothing a broken form sends may be read as "never": only the explicit flag."""
    assert _expiry_days({"never_expires": True}) is None
    for body in ({"expires_in_days": 0}, {"expires_in_days": -1}):
        with pytest.raises(ValueError, match="between 1 and"):
            _expiry_days(body)
    with pytest.raises(ValueError, match="whole number"):
        _expiry_days({"expires_in_days": ""})
    assert _expiry_days({"never_expires": False}) == DEFAULT_TOKEN_DAYS


def test_a_term_and_never_together_are_refused() -> None:
    with pytest.raises(ValueError, match="cannot both be given"):
        _expiry_days({"never_expires": True, "expires_in_days": 30})


def test_a_boolean_is_not_a_number_of_days() -> None:
    """``True`` is an int in Python and would quietly mean a one-day token."""
    with pytest.raises(ValueError, match="whole number"):
        _expiry_days({"expires_in_days": True})


def test_an_absurd_term_is_refused() -> None:
    with pytest.raises(ValueError, match="between 1 and"):
        _expiry_days({"expires_in_days": MAX_TOKEN_DAYS + 1})
    # A number sent as text is a client bug, not a term.
    with pytest.raises(ValueError, match="whole number"):
        _expiry_days({"expires_in_days": "90"})


# --------------------------------------------------------------------- the enforcement


def test_a_past_deadline_expires_and_a_future_one_does_not() -> None:
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert identity_has_expired(_identity_with(past)) is True
    assert identity_has_expired(_identity_with(future)) is False
    assert identity_has_expired(_identity_with(None)) is False


def test_an_unreadable_deadline_counts_as_expired() -> None:
    """Fail closed: a deadline nobody can parse is not a licence to keep working."""
    assert identity_has_expired(_identity_with("not-a-date")) is True


def test_an_expired_token_says_so_instead_of_saying_it_is_wrong(tmp_path: Path) -> None:
    """ERR-063 and ERR-064 both cost a day because a message blamed the wrong thing."""
    from miautrix_itflow_mcp.config import hash_token
    from miautrix_itflow_mcp.identity import TokenAuthenticator

    token = "FAKE-expiry-probe-token"

    class _Settings:
        identities = (
            Identity(
                name="stale",
                role=Role.READER,
                client_ids=frozenset({0}),
                expires_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
            ),
        )
        credentials = ()

    from miautrix_itflow_mcp.config import TokenCredential

    settings = _Settings()
    settings.credentials = (TokenCredential("stale", hash_token(token)),)  # type: ignore[misc]
    authenticator = TokenAuthenticator(settings)  # type: ignore[arg-type]
    with pytest.raises(AppError) as raised:
        authenticator.authenticate(token)
    assert raised.value.code is ErrorCode.UNAUTHENTICATED
    assert "expired" in str(raised.value).lower()


# ------------------------------------------------------------- end to end, panel to db


async def test_enrolment_applies_the_default_term(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "defaulted")
        row = await _identity(client, headers, "defaulted")
        assert row["expires_at"] is not None
        days = (datetime.fromisoformat(row["expires_at"]) - datetime.now(UTC)).days
        assert 88 <= days <= 90


async def test_an_operator_can_choose_a_shorter_term(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "short",
                "role": "reader",
                "client_ids": [0],
                "expires_in_days": 7,
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 201, response.text
        row = await _identity(client, headers, "short")
        days = (datetime.fromisoformat(row["expires_at"]) - datetime.now(UTC)).days
        assert 5 <= days <= 7


async def test_an_operator_can_choose_no_expiry_at_all(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "forever",
                "role": "reader",
                "client_ids": [0],
                "never_expires": True,
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 201, response.text
        assert (await _identity(client, headers, "forever"))["expires_at"] is None


async def test_a_nonsense_term_is_refused_without_creating_anything(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        response = await client.post(
            "/api/identities",
            json={
                "name": "rejected",
                "role": "reader",
                "client_ids": [0],
                "expires_in_days": 99999,
                "csrf_token": headers["X-CSRF-Token"],
            },
            headers=headers,
        )
        assert response.status_code == 400
        listed = await client.get("/api/identities", headers=headers)
        assert all(item["name"] != "rejected" for item in listed.json()["identities"])


async def test_rotation_restarts_the_clock(tmp_path: Path) -> None:
    """A new secret on the old deadline would be half a rotation."""
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "renewed")
        await admin.database.admin_write(
            lambda db: (
                db.execute(
                    "UPDATE identities SET expires_at=? WHERE name='renewed'",
                    ((datetime.now(UTC) + timedelta(days=2)).isoformat(),),
                )
                is not None
            )
        )
        response = await client.post(
            "/api/identities/renewed/token",
            json={"expires_in_days": 30, "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        row = await _identity(client, headers, "renewed")
        days = (datetime.fromisoformat(row["expires_at"]) - datetime.now(UTC)).days
        assert 28 <= days <= 30


async def test_rotation_can_also_issue_a_token_that_never_expires(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (_admin, client):
        headers = await _login(client)
        await _create(client, headers, "unbounded")
        response = await client.post(
            "/api/identities/unbounded/token",
            json={"never_expires": True, "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert (await _identity(client, headers, "unbounded"))["expires_at"] is None


async def test_rotation_refuses_a_nonsense_term_and_keeps_the_old_token(tmp_path: Path) -> None:
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        token = await _create(client, headers, "kept")
        response = await client.post(
            "/api/identities/kept/token",
            json={"expires_in_days": 0, "csrf_token": headers["X-CSRF-Token"]},
            headers=headers,
        )
        assert response.status_code == 400
        from miautrix_itflow_mcp.config import hash_token

        stored = await admin.database.admin_read(
            lambda db: db.execute(
                "SELECT token_sha256 FROM identities WHERE name='kept'"
            ).fetchone()[0]
        )
        assert stored == hash_token(token), "a refused term still replaced the token"


async def test_the_deadline_reaches_the_running_runtime(tmp_path: Path) -> None:
    """A deadline only in SQLite enforces nothing; it has to reach the authenticator."""
    async with _panel(tmp_path) as (admin, client):
        headers = await _login(client)
        await _create(client, headers, "live")
        mapping = await admin.load_identity_mapping()
        entries = [
            item
            for item in mapping["identity"]  # type: ignore[index,union-attr]
            if item["name"] == "live"  # type: ignore[index]
        ]
        assert entries and entries[0]["expires_at"]  # type: ignore[index]
        snapshot = admin.snapshot
        assert snapshot is not None
        live = [item for item in snapshot.current().identities if item.name == "live"]
        assert live and live[0].expires_at, "the runtime cannot enforce what it never saw"
