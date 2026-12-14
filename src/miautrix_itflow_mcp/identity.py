"""Identity providers for stdio and authenticated HTTP requests."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import UTC, datetime

from .config import Settings, SettingsSnapshot, hash_token
from .errors import AppError, ErrorCode
from .models import Identity
from .runtime import RuntimeSnapshot


class TokenAuthenticator:
    """Resolve bearer tokens against configured SHA-256 credentials."""

    def __init__(self, settings: Settings) -> None:
        self._identities = {identity.name: identity for identity in settings.identities}
        self._credentials = settings.credentials

    def authenticate(self, token: str | None) -> Identity:
        if not token:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is required.")
        candidate = hash_token(token)
        found: str | None = None
        for credential in self._credentials:
            matches = hmac.compare_digest(candidate, credential.token_sha256)
            if matches:
                found = credential.identity_name
        if found is None or found not in self._identities:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is invalid.")
        identity = self._identities[found]
        if identity_has_expired(identity):
            # A reason of its own, on purpose. Strictly, telling the caller the token
            # expired admits it was once real, which an unknown token does not. That is
            # worth it: whoever holds an expired token already holds it, guessing a
            # 32-byte token is not a threat worth shaping messages around, and the
            # alternative is the failure mode this project keeps paying for -- ERR-063
            # and ERR-064 both cost a day because the panel blamed the password for
            # something that was not the password. An agent must be able to tell
            # "rotate my token" from "my token is wrong".
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication has expired.")
        return identity


class StdioIdentityProvider:
    """Return the fixed identity selected for stdio transport."""

    def __init__(self, settings: Settings | SettingsSnapshot | RuntimeSnapshot) -> None:
        self._settings = settings

    def current(self) -> Identity:
        settings = (
            self._settings.current()
            if isinstance(self._settings, (SettingsSnapshot, RuntimeSnapshot))
            else self._settings
        )
        identity = settings.identity_named(settings.stdio_identity or "")
        if identity is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is unavailable.")
        if identity_has_expired(identity):
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication has expired.")
        return identity


class HttpIdentityProvider:
    """Resolve the current request's authenticated identity name."""

    def __init__(
        self,
        settings: Settings | SettingsSnapshot | RuntimeSnapshot,
        identity_name: Callable[[], str | None],
    ) -> None:
        self._settings = settings
        self._identity_name = identity_name

    def current(self) -> Identity:
        name = self._identity_name()
        settings = (
            self._settings.current()
            if isinstance(self._settings, (SettingsSnapshot, RuntimeSnapshot))
            else self._settings
        )
        identity = settings.identity_named(name or "")
        if identity is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is invalid.")
        # Checked again here, not only at the bearer check: a reload can retire a token
        # between authenticating a connection and serving a call on it.
        if identity_has_expired(identity):
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication has expired.")
        return identity


def identity_has_expired(identity: Identity, *, now: datetime | None = None) -> bool:
    """Whether an identity's bearer token is past its expiry.

    ``expires_at`` of None means it never expires, which is both the schema default and
    the owner's explicit option. An unparseable value is treated as **expired**: a date
    nobody can read is not a licence to keep working, and validation should have caught
    it long before here.
    """
    if not identity.expires_at:
        return False
    try:
        deadline = datetime.fromisoformat(identity.expires_at)
    except ValueError:
        return True
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) >= deadline
