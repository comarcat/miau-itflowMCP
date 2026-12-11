from __future__ import annotations

from types import SimpleNamespace

import pytest

from miautrix_itflow_mcp.config import TokenCredential, hash_token
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.identity import (
    HttpIdentityProvider,
    StdioIdentityProvider,
    TokenAuthenticator,
)
from miautrix_itflow_mcp.models import Identity, Role


def setup_settings():
    identities = (
        Identity("reader-a", Role.READER, frozenset({0})),
        Identity("reader-b", Role.READER, frozenset({1})),
    )
    credentials = (
        TokenCredential("reader-a", hash_token("fake-token-a")),
        TokenCredential("reader-b", hash_token("fake-token-b")),
    )
    return SimpleNamespace(
        identities=identities,
        credentials=credentials,
        stdio_identity="reader-a",
        identity_named=lambda name: next((item for item in identities if item.name == name), None),
    )


def test_token_maps_to_identity_without_token_on_identity() -> None:
    auth = TokenAuthenticator(setup_settings())
    assert auth.authenticate("fake-token-b").name == "reader-b"
    assert not hasattr(auth.authenticate("fake-token-a"), "token")


@pytest.mark.parametrize("token", [None, "", "not-a-token"])
def test_missing_or_unknown_token_is_unauthenticated(token) -> None:
    with pytest.raises(AppError) as caught:
        TokenAuthenticator(setup_settings()).authenticate(token)
    assert caught.value.code is ErrorCode.UNAUTHENTICATED
    assert token is None or not token or token not in str(caught.value)


def test_token_comparison_visits_every_record(monkeypatch) -> None:
    import miautrix_itflow_mcp.identity as module

    calls = 0
    original = module.hmac.compare_digest

    def counted(left, right):
        nonlocal calls
        calls += 1
        return original(left, right)

    monkeypatch.setattr(module.hmac, "compare_digest", counted)
    auth = TokenAuthenticator(setup_settings())
    auth.authenticate("fake-token-a")
    assert calls == 2


def test_stdio_fixed_and_http_unknown_name_behavior() -> None:
    settings = setup_settings()
    assert StdioIdentityProvider(settings).current().name == "reader-a"
    provider = HttpIdentityProvider(settings, lambda: "missing")
    with pytest.raises(AppError) as caught:
        provider.current()
    assert caught.value.code is ErrorCode.UNAUTHENTICATED
