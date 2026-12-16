"""Scoped credential metadata and secret-safe credential writes."""

from __future__ import annotations

import secrets
import string
from collections.abc import Mapping
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from ..endpoints import ReadEndpoint, WriteEndpoint
from ..entities import Client, Credential
from ..errors import AppError, ErrorCode
from ..models import OperationId, Scope, ToolName, ToolResult
from ..ports import AppContext, Plan, ReadOutcome, ScopedItem, Step, VerifiedEntity
from ..text import contains_ref
from . import register_tool

_PASSWORD_ALPHABET = string.ascii_letters + string.digits + "-_"
_NOT_VERIFIED = "The credential secret was not verified by re-reading it."


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _ListArgs(_Args):
    client_id: StrictInt | None = Field(default=None, ge=0)
    credential_id: StrictInt | None = Field(default=None, gt=0)
    search: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    limit: StrictInt = Field(default=50, ge=1, le=100)
    offset: StrictInt = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _valid_search(self) -> _ListArgs:
        if self.search is not None and (
            not self.search.strip() or any(ord(ch) < 32 for ch in self.search)
        ):
            raise ValueError("invalid search")
        return self


class _CreateArgs(_Args):
    name: StrictStr = Field(min_length=1, max_length=200)
    operation_id: OperationId
    client_id: StrictInt = Field(default=0, ge=0)
    description: StrictStr | None = Field(default=None, max_length=500)
    category: StrictStr | None = Field(default=None, max_length=200)
    uri: StrictStr | None = Field(default=None, max_length=500)
    uri_2: StrictStr | None = Field(default=None, max_length=500)
    username: StrictStr | None = Field(default=None)
    password: StrictStr | None = Field(default=None)
    generate_length: StrictInt = Field(default=32, ge=16, le=128)
    favorite: StrictBool = False
    folder_id: StrictInt | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_password_mode(self) -> _CreateArgs:
        if self.password is not None and "generate_length" in self.model_fields_set:
            raise ValueError("choose either password or generated mode")
        return self


class _UpdateArgs(_Args):
    credential_id: StrictInt = Field(gt=0)
    client_id: StrictInt = Field(ge=0)
    operation_id: OperationId
    expected_updated_at: StrictStr | None = Field(default=None, max_length=32)
    name: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    description: StrictStr | None = Field(default=None, max_length=500)
    category: StrictStr | None = Field(default=None, max_length=200)
    uri: StrictStr | None = Field(default=None, max_length=500)
    uri_2: StrictStr | None = Field(default=None, max_length=500)
    username: StrictStr | None = None
    password: StrictStr | None = None
    generate_length: StrictInt | None = Field(default=None, ge=16, le=128)
    rotate_password: StrictBool = False
    favorite: StrictBool | None = None
    folder_id: StrictInt | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_password_mode(self) -> _UpdateArgs:
        if self.password is not None and (
            "generate_length" in self.model_fields_set or self.rotate_password
        ):
            raise ValueError("choose either password or generated mode")
        return self


def _validate_cleartext(value: str | None, field: str) -> None:
    if value is not None and len(value.encode("utf-8")) > 350:
        raise AppError(ErrorCode.INVALID_INPUT, f"{field} exceeds the 350-byte ITFlow limit.")


def _safe(row: Mapping[str, Any]) -> Credential:
    return Credential.from_api(row)


async def _read(app: AppContext, args: _ListArgs) -> ToolResult:
    async def call(_identity: Any) -> ReadOutcome:
        params: dict[str, int | str] = {}
        if args.client_id is not None:
            params["client_id"] = args.client_id
        if args.credential_id is not None:
            params["credential_id"] = args.credential_id
        rows = await app.api.read_all(ReadEndpoint.CREDENTIALS, params, max_items=1000)
        credentials = [_safe(row) for row in rows]
        # The client scope comes from the ITFlow row. Credential ID is an additional,
        # default-deny allowlist; it can never widen the identity's client scope.
        credentials = [
            item
            for item in credentials
            if app.policy.allows(
                _identity,
                Scope(client_id=item.credential_client_id, credential_id=item.credential_id),
            )
        ]
        if args.search is not None:
            needle = args.search.casefold()
            credentials = [
                item
                for item in credentials
                if needle in (item.credential_name or "").casefold()
                or needle in (item.credential_uri or "").casefold()
                or needle in (item.credential_uri_2 or "").casefold()
            ]
        credentials = credentials[args.offset : args.offset + args.limit]
        return ReadOutcome.listing(
            "credential",
            [
                ScopedItem(
                    Scope(client_id=item.credential_client_id, credential_id=item.credential_id),
                    item.to_data(),
                )
                for item in credentials
            ],
        )

    return await app.runner.read(ToolName.LIST_CREDENTIALS, call)


def _password(args: _CreateArgs | _UpdateArgs, *, rotation: bool) -> str | None:
    if args.password is not None:
        _validate_cleartext(args.password, "password")
        return args.password
    if rotation and not (
        getattr(args, "rotate_password", False) or args.generate_length is not None
    ):
        return None
    length = args.generate_length or 32
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


async def _create(app: AppContext, args: _CreateArgs) -> ToolResult:
    password = _password(args, rotation=False)
    _validate_cleartext(args.username, "username")
    if not args.name.strip():
        raise AppError(ErrorCode.INVALID_INPUT, "Credential name cannot be empty.")
    if password is None:
        raise AppError(ErrorCode.INVALID_INPUT, "A credential password is required.")

    async def prepare(_identity: Any, ref: str) -> Plan:
        if args.client_id != 0:
            clients = await app.api.read_all(ReadEndpoint.CLIENTS)
            if not any(Client.from_api(row).client_id == args.client_id for row in clients):
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
        body: dict[str, Any] = {
            "credential_name": args.name.strip(),
            "credential_client_id": args.client_id,
            "credential_password": password,
            "credential_description": args.description or "",
            "credential_favorite": int(args.favorite),
            "credential_note": ref,
        }
        for key, value in (
            ("credential_category", args.category),
            ("credential_uri", args.uri),
            ("credential_uri_2", args.uri_2),
            ("credential_username", args.username),
            ("credential_folder_id", args.folder_id),
        ):
            if value is not None:
                body[key] = value

        async def verify(written: Any) -> VerifiedEntity:
            if written.insert_id is None:
                raise AppError(ErrorCode.INTERNAL, "ITFlow did not return the new credential ID.")
            rows = await app.api.read(
                ReadEndpoint.CREDENTIALS, {"credential_id": written.insert_id}
            )
            if not rows:
                raise AppError(ErrorCode.PRECONDITION_FAILED, "Credential could not be re-read.")
            credential = _safe(rows[0])
            warnings = _verification_warnings(credential, body)
            return VerifiedEntity(
                credential.credential_id,
                credential.to_data(),
                verified=not warnings,
                warnings=(*warnings, _NOT_VERIFIED),
            )

        async def reconcile() -> VerifiedEntity | None:
            rows = await app.api.read_all(ReadEndpoint.CREDENTIALS, {"client_id": args.client_id})
            matches = [_safe(row) for row in rows if contains_ref(row.get("credential_note"), ref)]
            if len(matches) > 1:
                raise AppError(ErrorCode.CONFLICT, "Several credentials match this operation.")
            if not matches:
                return None
            credential = matches[0]
            warnings = _verification_warnings(credential, body)
            return VerifiedEntity(
                credential.credential_id,
                credential.to_data(),
                verified=not warnings,
                warnings=(*warnings, _NOT_VERIFIED),
            )

        return Plan(
            "credential",
            Scope(client_id=args.client_id),
            (Step("create_credential", WriteEndpoint.CREDENTIALS_CREATE, body, verify, reconcile),),
        )

    return await app.runner.mutate(
        ToolName.CREATE_CREDENTIAL,
        args.operation_id,
        args.model_dump(mode="json"),
        prepare,
    )


def _verification_warnings(credential: Credential, body: Mapping[str, Any]) -> tuple[str, ...]:
    checks = {
        "credential_name": credential.credential_name,
        "credential_client_id": credential.credential_client_id,
        "credential_uri": credential.credential_uri or "",
    }
    warnings = [
        f"{field}: ITFlow stored a different value."
        for field, expected in checks.items()
        if field in body and expected != body[field]
    ]
    if "credential_username" in body and bool(credential.credential_username) != bool(
        body["credential_username"]
    ):
        warnings.append("credential_username: ITFlow stored different presence.")
    return tuple(warnings)


async def _update(app: AppContext, args: _UpdateArgs) -> ToolResult:
    password = _password(args, rotation=True)
    _validate_cleartext(args.username, "username")
    if args.name is not None and not args.name.strip():
        raise AppError(ErrorCode.INVALID_INPUT, "Credential name cannot be empty.")
    fields = (
        "name",
        "description",
        "category",
        "uri",
        "uri_2",
        "username",
        "favorite",
        "folder_id",
    )
    if password is None and not any(getattr(args, field) is not None for field in fields):
        raise AppError(ErrorCode.INVALID_INPUT, "At least one credential field must be supplied.")

    async def prepare(identity: Any, _ref: str) -> Plan:
        rows = await app.api.read(ReadEndpoint.CREDENTIALS, {"credential_id": args.credential_id})
        if not rows:
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
        current = _safe(rows[0])
        scope = current.scope()
        app.policy.authorize_scope(identity, ToolName.UPDATE_CREDENTIAL, scope)
        if args.client_id != current.credential_client_id:
            raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
        if args.expected_updated_at is not None and args.expected_updated_at != (
            current.credential_updated_at or ""
        ):
            raise AppError(ErrorCode.CONFLICT, "The credential changed since it was read.")
        body: dict[str, Any] = {
            "credential_id": current.credential_id,
            "credential_client_id": current.credential_client_id,
        }
        for arg, key in (
            ("name", "credential_name"),
            ("description", "credential_description"),
            ("category", "credential_category"),
            ("uri", "credential_uri"),
            ("uri_2", "credential_uri_2"),
            ("username", "credential_username"),
            ("favorite", "credential_favorite"),
            ("folder_id", "credential_folder_id"),
        ):
            value = getattr(args, arg)
            if value is not None:
                body[key] = int(value) if arg == "favorite" else value
        if password is not None:
            body["credential_password"] = password

        async def check() -> None:
            latest = await app.api.read(
                ReadEndpoint.CREDENTIALS, {"credential_id": current.credential_id}
            )
            if not latest:
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            entity = _safe(latest[0])
            app.policy.authorize_scope(identity, ToolName.UPDATE_CREDENTIAL, entity.scope())
            if args.client_id != entity.credential_client_id:
                raise AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")
            if args.expected_updated_at is not None and args.expected_updated_at != (
                entity.credential_updated_at or ""
            ):
                raise AppError(ErrorCode.CONFLICT, "The credential changed since it was read.")

        async def verify(_written: Any) -> VerifiedEntity:
            latest = await app.api.read(
                ReadEndpoint.CREDENTIALS, {"credential_id": current.credential_id}
            )
            if not latest:
                raise AppError(ErrorCode.PRECONDITION_FAILED, "Credential could not be re-read.")
            credential = _safe(latest[0])
            differences = _verification_warnings(credential, body)
            warnings = list(differences)
            if password is not None:
                warnings.append(_NOT_VERIFIED)
            return VerifiedEntity(
                credential.credential_id,
                credential.to_data(),
                verified=not differences,
                warnings=tuple(warnings),
            )

        async def reconcile() -> VerifiedEntity | None:
            latest = await app.api.read(
                ReadEndpoint.CREDENTIALS, {"credential_id": current.credential_id}
            )
            if not latest:
                return None
            credential = _safe(latest[0])
            differences = _verification_warnings(credential, body)
            warnings = list(differences)
            if password is not None:
                warnings.append(_NOT_VERIFIED)
            return VerifiedEntity(
                credential.credential_id,
                credential.to_data(),
                verified=not differences,
                warnings=tuple(warnings),
            )

        return Plan(
            "credential",
            scope,
            (Step("update_credential", WriteEndpoint.CREDENTIALS_UPDATE, body, verify, reconcile),),
            precheck=check,
        )

    return await app.runner.mutate(
        ToolName.UPDATE_CREDENTIAL,
        args.operation_id,
        args.model_dump(mode="json"),
        prepare,
    )


def register(mcp: MCPServer, app: AppContext) -> None:
    """Register credentials only when the client has its decrypt password configured."""
    if getattr(app.settings, "itflow_decrypt_password", None) is None:
        return

    async def list_handler(args: _ListArgs) -> ToolResult:
        return await _read(app, args)

    async def create_handler(args: _CreateArgs) -> ToolResult:
        return await _create(app, args)

    async def update_handler(args: _UpdateArgs) -> ToolResult:
        return await _update(app, args)

    register_tool(
        mcp,
        app,
        ToolName.LIST_CREDENTIALS,
        _ListArgs,
        list_handler,
        description=(
            "List credentials in your authorized client scope. Password and OTP seed are always "
            "discarded server-side. Username is returned because it is not a secret by itself."
        ),
        destructive=False,
    )
    register_tool(
        mcp,
        app,
        ToolName.CREATE_CREDENTIAL,
        _CreateArgs,
        create_handler,
        description=(
            "Create a credential. By default the MCP generates a 32-character password using "
            "ASCII letters, digits, hyphen, and underscore. This avoids punctuation rejected by "
            "many login forms. Explicit password values have passed through the model and are no "
            "longer secret from it; generated mode is preferred."
        ),
        destructive=False,
    )
    register_tool(
        mcp,
        app,
        ToolName.UPDATE_CREDENTIAL,
        _UpdateArgs,
        update_handler,
        description=(
            "Update only supplied credential fields. To rotate its password, set "
            "rotate_password=true (generated 32-character default; generate_length may choose "
            "16-128) or pass password explicitly. An explicit password has passed through the "
            "model and is no longer secret from it. The secret itself is not verified by "
            "re-reading."
        ),
        destructive=True,
    )
