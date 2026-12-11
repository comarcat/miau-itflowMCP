"""Identity providers for stdio and authenticated HTTP requests."""

from __future__ import annotations

import hmac
from collections.abc import Callable

from .config import Settings, hash_token
from .errors import AppError, ErrorCode
from .models import Identity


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
        return self._identities[found]


class StdioIdentityProvider:
    """Return the fixed identity selected for stdio transport."""

    def __init__(self, settings: Settings) -> None:
        self._identity = settings.identity_named(settings.stdio_identity or "")

    def current(self) -> Identity:
        if self._identity is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is unavailable.")
        return self._identity


class HttpIdentityProvider:
    """Resolve the current request's authenticated identity name."""

    def __init__(self, settings: Settings, identity_name: Callable[[], str | None]) -> None:
        self._settings = settings
        self._identity_name = identity_name

    def current(self) -> Identity:
        name = self._identity_name()
        identity = self._settings.identity_named(name or "")
        if identity is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is invalid.")
        return identity
