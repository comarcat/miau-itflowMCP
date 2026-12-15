"""Atomic runtime generations and identity-selected ITFlow client pools."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context, Token
from dataclasses import dataclass, field
from typing import Any

from .client import HttpxITFlowApi
from .config import Settings
from .endpoints import ReadEndpoint, WriteEndpoint
from .errors import AppError, ErrorCode
from .ports import WriteResult

ClientFactory = Callable[[Settings, str], HttpxITFlowApi]


_active_lease: contextvars.ContextVar[GenerationLease | None] = contextvars.ContextVar(
    "miautrix_itflow_mcp_generation", default=None
)
_active_identity: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "miautrix_itflow_mcp_api_identity", default=None
)


@dataclass(slots=True)
class _Generation:
    settings: Settings
    clients_by_identity: dict[str, HttpxITFlowApi]
    clients_by_key_id: dict[bytes, HttpxITFlowApi]
    identity_key_ids: dict[str, bytes] = field(default_factory=dict)
    number: int = 0
    references: int = 0
    retired: bool = False
    closed: bool = False
    close_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class GenerationLease:
    """Hold a generation alive until an authenticated request or operation drains."""

    def __init__(self, owner: RuntimeSnapshot, generation: _Generation) -> None:
        self.owner = owner
        self.generation = generation
        self._released = False

    async def release(self) -> None:
        await self.owner._release(self)


class RuntimeSnapshot:
    """Publish settings and their complete API client pool as one generation."""

    def __init__(
        self,
        settings: Settings,
        identity_api_keys: Mapping[str, str] | None = None,
        *,
        client_factory: ClientFactory = lambda settings, key: HttpxITFlowApi(
            settings, api_key=key, decrypt_password=settings.itflow_decrypt_password
        ),
    ) -> None:
        self._lock = threading.RLock()
        self._client_factory = client_factory
        self._current = self._build(settings, identity_api_keys or {}, client_factory)
        self._closed = False

    @staticmethod
    def _build(
        settings: Settings,
        identity_api_keys: Mapping[str, str],
        client_factory: ClientFactory,
    ) -> _Generation:
        by_identity: dict[str, HttpxITFlowApi] = {}
        by_key_id: dict[bytes, HttpxITFlowApi] = {}
        identity_key_ids: dict[str, bytes] = {}
        process_key = settings.itflow_api_key.reveal()
        for identity in settings.identities:
            key = identity_api_keys.get(identity.name, process_key)
            key_id = hashlib.sha256(key.encode("utf-8")).digest()
            identity_key_ids[identity.name] = key_id
            client = by_key_id.get(key_id)
            if client is None:
                client = client_factory(settings, key)
                by_key_id[key_id] = client
            by_identity[identity.name] = client
        return _Generation(settings, by_identity, by_key_id, identity_key_ids)

    def current(self) -> Settings:
        lease = _active_lease.get()
        if lease is not None and lease.owner is self:
            return lease.generation.settings
        with self._lock:
            return self._current.settings

    def _active_generation(self) -> _Generation:
        lease = _active_lease.get()
        if lease is not None and lease.owner is self:
            return lease.generation
        with self._lock:
            return self._current

    def api_for_active_identity(self) -> HttpxITFlowApi:
        identity_name = _active_identity.get()
        if identity_name is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is required.")
        client = self._active_generation().clients_by_identity.get(identity_name)
        if client is None:
            raise AppError(ErrorCode.UNAUTHENTICATED, "Authentication is invalid.")
        return client

    def api_for_identity(self, identity_name: str) -> HttpxITFlowApi | None:
        """The client bound to a named identity, without binding it as the active one.

        The panel needs this for the per-identity connection test (I11): it has no MCP
        session to bind, and faking one would mean the test ran as somebody else and
        proved nothing about the identity being tested.
        """
        return self._active_generation().clients_by_identity.get(identity_name)

    def active_generation_number(self) -> int:
        return self._active_generation().number

    def identity_api_keys_match(self, expected: Mapping[str, str]) -> bool:
        """Compare the active client key IDs with an expected identity key mapping."""
        generation = self._active_generation()
        process_key = generation.settings.itflow_api_key.reveal()
        expected_ids = {
            identity.name: hashlib.sha256(
                expected.get(identity.name, process_key).encode("utf-8")
            ).digest()
            for identity in generation.settings.identities
        }
        return expected_ids == generation.identity_key_ids

    def published_generation_matches(
        self, expected_settings: Settings, expected_keys: Mapping[str, str]
    ) -> bool:
        """Prove the published generation matches persisted settings, ignoring request leases."""
        from dataclasses import fields

        with self._lock:
            generation = self._current
            settings_match = all(
                (
                    hmac.compare_digest(
                        generation.settings.itflow_api_key.reveal(),
                        expected_settings.itflow_api_key.reveal(),
                    )
                    if item.name == "itflow_api_key"
                    else getattr(generation.settings, item.name)
                    == getattr(expected_settings, item.name)
                )
                for item in fields(expected_settings)
            )
            process_key = generation.settings.itflow_api_key.reveal()
            expected_ids = {
                identity.name: hashlib.sha256(
                    expected_keys.get(identity.name, process_key).encode("utf-8")
                ).digest()
                for identity in generation.settings.identities
            }
            return settings_match and expected_ids == generation.identity_key_ids

    def active_identity_name(self) -> str | None:
        return _active_identity.get()

    def _retain_active(self) -> GenerationLease:
        active = _active_lease.get()
        with self._lock:
            generation = (
                active.generation if active is not None and active.owner is self else self._current
            )
            if self._closed or generation.closed:
                raise RuntimeError("The runtime generation is closed.")
            generation.references += 1
        return GenerationLease(self, generation)

    @asynccontextmanager
    async def pin(self) -> AsyncIterator[GenerationLease]:
        lease = self._retain_active()
        token = _active_lease.set(lease)
        try:
            yield lease
        finally:
            _active_lease.reset(token)
            await lease.release()

    @contextmanager
    def bind_identity(self, identity_name: str) -> Iterator[None]:
        token = _active_identity.set(identity_name)
        try:
            yield
        finally:
            _active_identity.reset(token)

    def task_context(self, identity_name: str) -> tuple[Context, GenerationLease]:
        lease = self._retain_active()
        context = Context()
        context.run(_active_lease.set, lease)
        context.run(_active_identity.set, identity_name)
        return context, lease

    def begin_operation(
        self, identity_name: str
    ) -> tuple[Token[GenerationLease | None], Token[str | None], GenerationLease]:
        lease = self._retain_active()
        lease_token = _active_lease.set(lease)
        identity_token = _active_identity.set(identity_name)
        return lease_token, identity_token, lease

    async def end_operation(
        self,
        tokens: tuple[Token[GenerationLease | None], Token[str | None], GenerationLease],
    ) -> None:
        lease_token, identity_token, lease = tokens
        _active_identity.reset(identity_token)
        _active_lease.reset(lease_token)
        await lease.release()

    async def replace(
        self, settings: Settings, identity_api_keys: Mapping[str, str] | None = None
    ) -> int:
        candidate = self._build(settings, identity_api_keys or {}, self._client_factory)
        close_now: _Generation | None
        with self._lock:
            if self._closed:
                close_now = candidate
                closed = True
                generation_number = -1
            else:
                closed = False
                old = self._current
                self._current = candidate
                old.retired = True
                candidate.number = old.number + 1
                generation_number = candidate.number
                close_now = old if old.references == 0 else None
        if closed:
            if close_now is not None:
                await self._close_generation(close_now)
            raise RuntimeError("The runtime snapshot is closed.")
        if close_now is not None:
            await self._close_generation(close_now)
        return generation_number

    async def _release(self, lease: GenerationLease) -> None:
        if lease._released:
            return
        lease._released = True
        generation = lease.generation
        with self._lock:
            generation.references -= 1
            close_now = generation if generation.retired and generation.references == 0 else None
        if close_now is not None:
            await self._close_generation(close_now)

    @staticmethod
    async def _close_generation(generation: _Generation) -> None:
        async with generation.close_lock:
            if generation.closed:
                return
            generation.closed = True
            await asyncio.gather(
                *(client.aclose() for client in set(generation.clients_by_key_id.values())),
                return_exceptions=True,
            )

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            generation = self._current
            generation.retired = True
            close_now = generation if generation.references == 0 else None
        if close_now is not None:
            await self._close_generation(close_now)

    async def release_task_lease(self, lease: GenerationLease) -> None:
        await lease.release()


class RuntimeITFlowApi:
    """Route existing ITFlowApi calls through the pinned identity generation."""

    def __init__(self, runtime: RuntimeSnapshot) -> None:
        self.runtime = runtime

    @property
    def compatibility_cache_key(self) -> tuple[str | None, int]:
        return (self.runtime.active_identity_name(), self.runtime.active_generation_number())

    async def read(
        self, endpoint: ReadEndpoint, params: Mapping[str, int | str] | None = None
    ) -> list[dict[str, Any]]:
        return await self.runtime.api_for_active_identity().read(endpoint, params)

    async def read_all(
        self,
        endpoint: ReadEndpoint,
        params: Mapping[str, int | str] | None = None,
        *,
        max_items: int = 1000,
    ) -> list[dict[str, Any]]:
        return await self.runtime.api_for_active_identity().read_all(
            endpoint, params, max_items=max_items
        )

    async def write(self, endpoint: WriteEndpoint, body: Mapping[str, Any]) -> WriteResult:
        return await self.runtime.api_for_active_identity().write(endpoint, body)
