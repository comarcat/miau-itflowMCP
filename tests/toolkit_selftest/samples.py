"""Sample tools that exist only to prove the kit, each with optional realistic defects.

The correct versions follow ARCHITECTURE.md section 5 and the rules in specs/2.0-common.md.
Every ``defect`` below is one real change in code an agent could plausibly write; the
code runs through the real client, runner, policy and MCP server. They are registered
with ``register_tool``, ``Plan``, ``Step`` and the real runner.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from tests.fakes.itflow import FakeITFlow
from tests.toolkit import HiddenState, MutationCase, ReadCase, Refusal, ToolKit

from miautrix_itflow_mcp.endpoints import ReadEndpoint, WriteEndpoint
from miautrix_itflow_mcp.entities import Project, ProjectStats, Reply, Task, Ticket
from miautrix_itflow_mcp.errors import AppError, ErrorCode
from miautrix_itflow_mcp.models import OperationId, Scope, ToolName, ToolResult
from miautrix_itflow_mcp.ports import (
    AppContext,
    Plan,
    ReadOutcome,
    ScopedItem,
    Step,
    VerifiedEntity,
    WriteResult,
)
from miautrix_itflow_mcp.text import contains_ref, to_itflow_html
from miautrix_itflow_mcp.tools import register_tool

LIST_FIELDS = (
    "ticket_id",
    "ticket_reference",
    "ticket_subject",
    "ticket_status",
    "ticket_client_id",
    "ticket_project_id",
)
_STRICT = ConfigDict(extra="forbid", strict=True)
_BAD_PLAIN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]|<\S")


def _plain(value: str | None) -> str | None:
    if value is not None and _BAD_PLAIN.search(value):
        raise ValueError("control characters and tags are not allowed")
    return value


class GetTicketArgs(BaseModel):
    model_config = _STRICT
    ticket_id: int = Field(ge=1)
    client_id: int | None = Field(default=None, ge=0, description="Only narrows or checks.")


class ListTicketsArgs(BaseModel):
    model_config = _STRICT
    project_id: int | None = Field(default=None, ge=1)


class NoteArgs(BaseModel):
    model_config = _STRICT
    ticket_id: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=5000)
    operation_id: OperationId
    client_id: int | None = Field(default=None, ge=0)


class LooseNoteArgs(NoteArgs):
    note: str = Field(max_length=5000)  # type: ignore[assignment]


class TaskArgs(BaseModel):
    model_config = _STRICT
    ticket_id: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=255)
    operation_id: OperationId
    check_name = field_validator("name")(_plain)


class UpdateArgs(BaseModel):
    model_config = _STRICT
    ticket_id: int = Field(ge=1)
    operation_id: OperationId
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    assigned_to: int | None = Field(default=None, ge=0)
    expected_updated_at: str | None = None
    check_subject = field_validator("subject")(_plain)

    @model_validator(mode="after")
    def _one_field(self) -> UpdateArgs:
        if self.subject is None and self.assigned_to is None:
            raise ValueError("at least one field to change is required")
        return self


class LaxUpdateArgs(UpdateArgs):
    """DEFECT model: also accepts a call that carries only ``expected_updated_at``."""

    @model_validator(mode="after")
    def _one_field(self) -> UpdateArgs:
        if self.subject is None and self.assigned_to is None and self.expected_updated_at is None:
            raise ValueError("at least one field is required")
        return self


class LooseUpdateArgs(UpdateArgs):
    """DEFECT model: an update without any field is accepted."""

    @model_validator(mode="after")
    def _one_field(self) -> UpdateArgs:
        return self


class ProjectArgs(BaseModel):
    model_config = _STRICT
    project_id: int = Field(ge=1)


class RenameProjectArgs(BaseModel):
    model_config = _STRICT
    project_id: int = Field(ge=1)
    operation_id: OperationId
    project_name: str = Field(min_length=1, max_length=255)
    expected_updated_at: str | None = None
    check_name = field_validator("project_name")(_plain)


class CompleteArgs(BaseModel):
    model_config = _STRICT
    task_id: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=5000)
    operation_id: OperationId


def _not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "The requested entity was not found.")


async def _ticket(app: AppContext, ticket_id: int) -> Ticket:
    rows = await app.api.read(ReadEndpoint.TICKETS, {"ticket_id": ticket_id})
    if not rows:
        raise _not_found()
    return Ticket.from_api(rows[0])


def _reply_entity(row: dict[str, Any]) -> VerifiedEntity:
    reply = Reply.from_api(row)
    return VerifiedEntity(reply.ticket_reply_id, reply.to_data())


def register_samples(kit: ToolKit, defect: str | None = None) -> None:
    """Register the sample tools on ``kit.server``; ``defect`` selects one broken variant."""
    mcp = kit.server

    def is_(name: str) -> bool:
        return defect == name

    def app() -> AppContext:
        return kit.app  # type: ignore[no-any-return]

    # ----------------------------------------------------------------- reads

    async def get_ticket(args: GetTicketArgs) -> ToolResult:
        async def read(identity: Any) -> ReadOutcome:
            ticket = await _ticket(app(), args.ticket_id)
            scope = ticket.scope()
            if is_("read_scope_from_args") and args.client_id is not None:
                # DEFECT: the scope is built from what the agent sent.
                scope = Scope(args.client_id, ticket.ticket_project_id, ticket.ticket_id)
            elif args.client_id is not None and args.client_id != ticket.ticket_client_id:
                raise _not_found()
            if is_("read_hidden_differs") and not app().policy.allows(identity, scope):
                # DEFECT: the tool answers a hidden ticket differently from a missing one.
                raise AppError(ErrorCode.FORBIDDEN, "You may not read this ticket.")
            data = ticket.to_data()
            row = (await app().api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id}))[0]
            if is_("read_undeclared_field"):
                data["ticket_prefix"] = row["ticket_prefix"]  # DEFECT: undeclared field
            if is_("read_url_key"):
                data["ticket_url_key"] = row["ticket_url_key"]  # DEFECT: secret returned
            return ReadOutcome.single("ticket", ticket.ticket_id, data, scope)

        return await app().runner.read(ToolName.GET_TICKET, read)

    async def list_tickets(args: ListTicketsArgs) -> ToolResult:
        async def read(_identity: Any) -> ReadOutcome:
            rows = await app().api.read_all(ReadEndpoint.TICKETS)
            tickets = [Ticket.from_api(row) for row in rows]
            if args.project_id is not None:
                tickets = [t for t in tickets if t.ticket_project_id == args.project_id]
            items = []
            for index, ticket in enumerate(tickets):
                full = ticket.to_data()
                data = {name: full[name] for name in LIST_FIELDS}
                if is_("list_count_leak"):
                    # DEFECT: "n of total" counts every row, hidden ones included.
                    data["ticket_subject"] = f"{data['ticket_subject']} [{index + 1}/{len(rows)}]"
                scope = ticket.scope()
                if is_("list_wrong_scope"):
                    scope = Scope(ticket.ticket_client_id)  # DEFECT: project and ticket dropped
                items.append(ScopedItem(scope, data))
            return ReadOutcome.listing("ticket_list", items)

        return await app().runner.read(ToolName.LIST_PROJECT_TICKETS, read)

    async def get_project(args: ProjectArgs) -> ToolResult:
        async def read(identity: Any) -> ReadOutcome:
            rows = await app().api.read(ReadEndpoint.PROJECTS, {"project_id": args.project_id})
            if not rows:
                raise _not_found()
            project = Project.from_api(rows[0])
            data = project.to_data()
            if not is_("embedded_unfiltered"):
                # The one place where a tool filters: embedded items of other clients.
                kept = [
                    ticket.to_data()
                    for ticket in project.tickets
                    if app().policy.allows(identity, ticket.scope())
                ]
                if len(kept) != len(project.tickets):
                    data["tickets"] = kept
                    if not is_("embedded_total_leak"):
                        data["stats"] = None  # totals would reveal what is hidden
            return ReadOutcome.single("project", project.project_id, data, project.scope())

        return await app().runner.read(ToolName.GET_PROJECT, read)

    # ------------------------------------------------------- add_internal_note

    async def add_note(args: NoteArgs) -> ToolResult:
        payload = args.model_dump(exclude={"operation_id"})
        if is_("payload_not_hashed"):
            payload = {}  # DEFECT: another payload under the same id is not noticed

        if is_("post_outside_runner"):
            # DEFECT: no runner at all: no role check, no reservation, no replay.
            ticket = await _ticket(app(), args.ticket_id)
            written = await app().api.write(
                WriteEndpoint.TICKET_REPLIES_CREATE,
                {
                    "ticket_id": args.ticket_id,
                    "client_id": ticket.ticket_client_id,
                    "ticket_reply": to_itflow_html(args.note),
                    "ticket_reply_type": "Internal",
                },
            )
            return ToolResult(
                ok=True,
                operation_id=args.operation_id,
                entity_type="reply",
                entity_id=written.insert_id,
                data={},
            )

        async def prepare(identity: Any, ref: str) -> Plan:
            ticket = await _ticket(app(), args.ticket_id)
            if is_("late_validation") and not args.note.strip():
                # DEFECT: validation after ITFlow was already read.
                raise AppError(ErrorCode.INVALID_INPUT, "The note must not be empty.")
            scope = ticket.scope()
            client_id = scope.client_id
            if is_("scope_from_args") and args.client_id is not None:
                # DEFECT: scope and body client come from the agent's argument.
                scope = Scope(args.client_id, ticket.ticket_project_id, ticket.ticket_id)
                client_id = args.client_id
            elif args.client_id is not None and args.client_id != ticket.ticket_client_id:
                raise _not_found()
            if is_("mutation_hidden_differs") and not app().policy.allows(identity, scope):
                # DEFECT: same code, different text for hidden and missing.
                raise AppError(ErrorCode.NOT_FOUND, "Not found in your scope.")
            if is_("refuse_before_authorize") and ticket.is_closed:
                # DEFECT: judges the state before authorizing the scope.
                raise AppError(ErrorCode.PRECONDITION_FAILED, "The ticket is closed.")
            app().policy.authorize_scope(identity, ToolName.ADD_INTERNAL_NOTE, scope)
            if ticket.is_closed:
                if is_("error_arg_value"):
                    # DEFECT: the error echoes the argument.
                    raise AppError(ErrorCode.PRECONDITION_FAILED, f"Cannot add {args.note!r}.")
                if is_("error_upstream_text"):
                    # DEFECT: the error carries text read from ITFlow.
                    raise AppError(
                        ErrorCode.PRECONDITION_FAILED, f"{ticket.ticket_subject} is closed."
                    )
                raise AppError(ErrorCode.PRECONDITION_FAILED, "The ticket is closed.")
            text = to_itflow_html(args.note)
            if not is_("ref_missing"):
                text += f"<br><br>{ref}"  # DEFECT when absent: nothing to reconcile by
            kind = "Public" if is_("public_reply") else "Internal"
            body: dict[str, Any] = {
                "ticket_id": args.ticket_id,
                "client_id": client_id,
                "ticket_reply": text,
                "ticket_reply_type": kind,
            }
            if is_("ticket_notify"):
                body["ticket_notify"] = 0  # DEFECT: C-05 forbids the field altogether
            if is_("post_in_prepare"):
                await app().api.write(WriteEndpoint.TICKET_REPLIES_CREATE, body)  # DEFECT

            async def replies() -> list[dict[str, Any]]:
                return await app().api.read_all(
                    ReadEndpoint.TICKET_REPLIES, {"ticket_id": args.ticket_id}
                )

            async def verify(written: WriteResult) -> VerifiedEntity:
                if is_("verify_no_compare"):
                    # DEFECT: trusts the POST answer, reads nothing.
                    return VerifiedEntity(written.insert_id or 0, {"ticket_reply": args.note})
                rows = await replies()
                row = next(
                    (r for r in rows if int(r["ticket_reply_id"]) == written.insert_id), None
                )
                if row is None:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "The note was not found.")
                if row["ticket_reply"] != text:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored ticket_reply differs.")
                if not is_("verify_skips_type") and row["ticket_reply_type"] != kind:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored type differs.")
                return _reply_entity(row)

            async def reconcile() -> VerifiedEntity | None:
                if is_("reconcile_none"):
                    return None  # DEFECT: never finds its own write
                if is_("reconcile_always_ok"):
                    return VerifiedEntity(args.ticket_id, {})  # DEFECT: claims success
                rows = await replies()
                if is_("reconcile_wrong_row"):
                    # DEFECT: matches on the text, so another operation's note is taken.
                    matches = [r for r in rows if args.note in (r.get("ticket_reply") or "")]
                else:
                    matches = [r for r in rows if contains_ref(r.get("ticket_reply"), ref)]
                if len(matches) > 1:
                    raise AppError(ErrorCode.CONFLICT, "Several notes match this operation.")
                return _reply_entity(matches[0]) if matches else None

            step = Step("note", WriteEndpoint.TICKET_REPLIES_CREATE, body, verify, reconcile)
            steps = (step,)
            if is_("post_twice"):
                # DEFECT: the same creation planned twice.
                steps = (step, Step("note_again", step.endpoint, body, verify, reconcile))
            return Plan("reply", scope, steps)

        return await app().runner.mutate(
            ToolName.ADD_INTERNAL_NOTE, args.operation_id, payload, prepare
        )

    # -------------------------------------------------------------- create_task

    async def create_task(args: TaskArgs) -> ToolResult:
        payload = args.model_dump(exclude={"operation_id"})

        async def prepare(identity: Any, _ref: str) -> Plan:
            ticket = await _ticket(app(), args.ticket_id)
            scope = ticket.scope()
            app().policy.authorize_scope(identity, ToolName.CREATE_TASK, scope)
            if ticket.is_closed or ticket.is_resolved:
                raise AppError(ErrorCode.PRECONDITION_FAILED, "The ticket is locked.")
            name = args.name.strip()

            async def tasks() -> list[Task]:
                rows = await app().api.read_all(ReadEndpoint.TASKS, {"ticket_id": args.ticket_id})
                return [Task.from_api(row) for row in rows]

            async def precheck() -> None:
                if any(task.task_name == name for task in await tasks()):
                    raise AppError(ErrorCode.CONFLICT, "A task with this name already exists.")

            if is_("precheck_in_prepare"):
                await precheck()  # DEFECT: fails again when the lost write is retried

            async def verify(written: WriteResult) -> VerifiedEntity:
                task = next((t for t in await tasks() if t.task_id == written.insert_id), None)
                if task is None or task.task_name != name:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored task_name differs.")
                return VerifiedEntity(task.task_id, task.to_data())

            async def reconcile() -> VerifiedEntity | None:
                matches = [t for t in await tasks() if t.task_name == name]
                if len(matches) > 1:
                    raise AppError(ErrorCode.CONFLICT, "Several tasks match.")
                return VerifiedEntity(matches[0].task_id, matches[0].to_data()) if matches else None

            body = {"ticket_id": args.ticket_id, "client_id": scope.client_id, "task_name": name}
            return Plan(
                "task",
                scope,
                (Step("task", WriteEndpoint.TASKS_CREATE, body, verify, reconcile),),
                precheck=None if is_("precheck_in_prepare") or is_("no_precheck") else precheck,
            )

        return await app().runner.mutate(ToolName.CREATE_TASK, args.operation_id, payload, prepare)

    # ------------------------------------------------------ update_work_package

    async def update_ticket(args: UpdateArgs) -> ToolResult:
        payload = args.model_dump(exclude={"operation_id"})

        async def prepare(identity: Any, _ref: str) -> Plan:
            ticket = await _ticket(app(), args.ticket_id)
            scope = ticket.scope()
            app_stale = is_("stale_before_authorize")

            async def stale(seen: Ticket | None = None) -> None:
                """Compare with what ITFlow holds now (``seen``: the prepare-time snapshot)."""
                if args.expected_updated_at is None or is_("expected_ignored"):
                    return
                current = seen or await _ticket(app(), args.ticket_id)
                stored = (
                    current.ticket_created_at
                    if is_("expected_wrong_field")
                    else current.ticket_updated_at
                )
                if args.expected_updated_at != stored:
                    raise AppError(ErrorCode.CONFLICT, "The ticket changed since it was read.")

            if is_("stale_check_in_prepare") or app_stale:
                await stale(ticket)  # DEFECT: before authorize / fails on the lost-write retry
            app().policy.authorize_scope(identity, ToolName.UPDATE_WORK_PACKAGE, scope)
            if ticket.is_closed:
                raise AppError(ErrorCode.PRECONDITION_FAILED, "The ticket is closed.")
            if is_("expected_prepare_only"):
                await stale(ticket)  # DEFECT: checked once, never again before the POST
            wanted: dict[str, Any] = {}
            if args.subject is not None and args.subject != ticket.ticket_subject:
                wanted["ticket_subject"] = args.subject
            if args.assigned_to is not None and args.assigned_to != (
                ticket.ticket_assigned_to or 0
            ):
                wanted["ticket_assigned_to"] = args.assigned_to
            # DEFECT when already_satisfied_wrong: only the subject is compared.
            nothing_to_do = (
                "ticket_subject" not in wanted if is_("already_satisfied_wrong") else not wanted
            )
            if nothing_to_do:
                return Plan(
                    "ticket",
                    scope,
                    (),
                    already_satisfied=VerifiedEntity(ticket.ticket_id, ticket.to_data()),
                )
            body: dict[str, Any] = {"ticket_id": args.ticket_id, "client_id": scope.client_id}
            if is_("update_extra_fields"):
                # DEFECT: fields the agent did not ask for travel along.
                body["ticket_subject"] = ticket.ticket_subject
                body["ticket_assigned_to"] = ticket.ticket_assigned_to or 0
            body.update(wanted)

            def matches(current: Ticket) -> bool:
                if current.ticket_subject != body.get("ticket_subject", current.ticket_subject):
                    return False
                if is_("verify_ignores_assignee"):
                    return True  # DEFECT: ITFlow turned an unknown assignee into 0, unnoticed
                return (current.ticket_assigned_to or 0) == body.get(
                    "ticket_assigned_to", current.ticket_assigned_to or 0
                )

            async def verify(_written: WriteResult) -> VerifiedEntity:
                current = await _ticket(app(), args.ticket_id)
                if not matches(current):
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored fields differ.")
                if is_("mutation_returns_raw_row"):
                    rows = await app().api.read(ReadEndpoint.TICKETS, {"ticket_id": args.ticket_id})
                    return VerifiedEntity(current.ticket_id, dict(rows[0]))  # DEFECT: raw row
                return VerifiedEntity(current.ticket_id, current.to_data())

            async def reconcile() -> VerifiedEntity | None:
                current = await _ticket(app(), args.ticket_id)
                if matches(current):
                    return VerifiedEntity(current.ticket_id, current.to_data())
                return None

            return Plan(
                "ticket",
                scope,
                (Step("update", WriteEndpoint.TICKETS_UPDATE, body, verify, reconcile),),
                precheck=(
                    None
                    if is_("stale_check_in_prepare") or app_stale or is_("expected_prepare_only")
                    else stale
                ),
            )

        return await app().runner.mutate(
            ToolName.UPDATE_WORK_PACKAGE, args.operation_id, payload, prepare
        )

    # --------------------------------------------------------------- update_project

    async def update_project(args: RenameProjectArgs) -> ToolResult:
        payload = args.model_dump(exclude={"operation_id"})

        async def read_project() -> Project:
            rows = await app().api.read(ReadEndpoint.PROJECTS, {"project_id": args.project_id})
            if not rows:
                raise _not_found()
            return Project.from_api(rows[0])

        async def prepare(identity: Any, _ref: str) -> Plan:
            project = await read_project()
            app().policy.authorize_scope(identity, ToolName.UPDATE_PROJECT, project.scope())

            def shown(current: Project, defect: str = "") -> dict[str, Any]:
                data = current.to_data()
                if is_(defect):
                    return data  # DEFECT: the embedded tickets of other clients stay in
                kept = [
                    ticket.to_data()
                    for ticket in current.tickets
                    if app().policy.allows(identity, ticket.scope())
                ]
                if len(kept) != len(current.tickets):
                    data["tickets"] = kept
                    if not is_("mutation_total_leak"):
                        data["stats"] = None
                return data

            async def stale() -> None:
                latest = await read_project()
                if args.expected_updated_at not in (None, latest.project_updated_at):
                    raise AppError(ErrorCode.CONFLICT, "The project changed since it was read.")

            if project.project_name == args.project_name:
                return Plan(
                    "project",
                    project.scope(),
                    (),
                    already_satisfied=VerifiedEntity(
                        project.project_id, shown(project, "satisfied_embedded_leak")
                    ),
                )
            body = {
                "project_id": args.project_id,
                "client_id": project.project_client_id,
                "project_name": args.project_name,
            }

            async def verify(_written: WriteResult) -> VerifiedEntity:
                current = await read_project()
                if current.project_name != args.project_name:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "Stored fields differ.")
                return VerifiedEntity(current.project_id, shown(current, "mutation_embedded_leak"))

            async def reconcile() -> VerifiedEntity | None:
                current = await read_project()
                if current.project_name != args.project_name:
                    return None
                return VerifiedEntity(current.project_id, shown(current))

            return Plan(
                "project",
                project.scope(),
                (Step("update", WriteEndpoint.PROJECTS_UPDATE, body, verify, reconcile),),
                precheck=stale,
            )

        return await app().runner.mutate(
            ToolName.UPDATE_PROJECT, args.operation_id, payload, prepare
        )

    # ------------------------------------------------------------ complete_task

    async def complete_task(args: CompleteArgs) -> ToolResult:
        payload = args.model_dump(exclude={"operation_id"})

        async def build(identity: Any, ref: str) -> tuple[Scope, Step, Step, VerifiedEntity | None]:
            rows = await app().api.read_all(ReadEndpoint.TASKS, {"task_id": args.task_id})
            if not rows:
                raise _not_found()
            task = Task.from_api(rows[0])
            ticket = await _ticket(app(), task.task_ticket_id)
            scope = task.scope(ticket)
            app().policy.authorize_scope(identity, ToolName.COMPLETE_TASK, scope)
            if ticket.is_closed:
                raise AppError(ErrorCode.PRECONDITION_FAILED, "The ticket is closed.")
            text = to_itflow_html(args.note) + f"<br><br>{ref}"
            note_body = {
                "ticket_id": ticket.ticket_id,
                "client_id": scope.client_id,
                "ticket_reply": text,
                "ticket_reply_type": "Internal",
            }

            async def replies() -> list[dict[str, Any]]:
                return await app().api.read_all(
                    ReadEndpoint.TICKET_REPLIES, {"ticket_id": ticket.ticket_id}
                )

            async def verify_note(written: WriteResult) -> VerifiedEntity:
                row = next(
                    (r for r in await replies() if int(r["ticket_reply_id"]) == written.insert_id),
                    None,
                )
                if (
                    row is None
                    or row["ticket_reply"] != text
                    or row["ticket_reply_type"] != "Internal"
                ):
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "The note differs.")
                return _reply_entity(row)

            async def reconcile_note() -> VerifiedEntity | None:
                matches = [r for r in await replies() if contains_ref(r.get("ticket_reply"), ref)]
                if len(matches) > 1:
                    raise AppError(ErrorCode.CONFLICT, "Several notes match.")
                return _reply_entity(matches[0]) if matches else None

            async def current_task() -> Task:
                found = await app().api.read_all(ReadEndpoint.TASKS, {"task_id": args.task_id})
                if not found:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "The task disappeared.")
                return Task.from_api(found[0])

            async def verify_done(_written: WriteResult) -> VerifiedEntity:
                done = await current_task()
                if not done.is_completed:
                    raise AppError(ErrorCode.PRECONDITION_FAILED, "The task is not completed.")
                return VerifiedEntity(done.task_id, done.to_data())

            async def reconcile_done() -> VerifiedEntity | None:
                done = await current_task()
                return VerifiedEntity(done.task_id, done.to_data()) if done.is_completed else None

            note_step = Step(
                "evidence_note",
                WriteEndpoint.TICKET_REPLIES_CREATE,
                note_body,
                verify_note,
                reconcile_note,
            )
            done_step = Step(
                "complete",
                WriteEndpoint.TASKS_COMPLETE,
                {"task_id": task.task_id, "client_id": scope.client_id},
                verify_done,
                reconcile_done,
            )
            satisfied = VerifiedEntity(task.task_id, task.to_data()) if task.is_completed else None
            return scope, note_step, done_step, satisfied

        async def prepare(identity: Any, ref: str) -> Plan:
            scope, note_step, done_step, satisfied = await build(identity, ref)
            if satisfied is not None:
                return Plan("task", scope, (), already_satisfied=satisfied)
            return Plan("task", scope, (note_step, done_step))

        if is_("second_step_after_uncertain"):
            # DEFECT: two runner operations in a row; the second runs whatever the first said.
            async def prepare_note(identity: Any, ref: str) -> Plan:
                scope, note_step, _done, _ = await build(identity, ref)
                return Plan("task", scope, (note_step,))

            async def prepare_done(identity: Any, ref: str) -> Plan:
                scope, _note, done_step, _ = await build(identity, ref)
                return Plan("task", scope, (done_step,))

            await app().runner.mutate(
                ToolName.COMPLETE_TASK,
                f"{args.operation_id}-a",
                {**payload, "part": "note"},
                prepare_note,
            )
            return await app().runner.mutate(
                ToolName.COMPLETE_TASK,
                f"{args.operation_id}-b",
                {**payload, "part": "done"},
                prepare_done,
            )
        return await app().runner.mutate(
            ToolName.COMPLETE_TASK, args.operation_id, payload, prepare
        )

    def add(
        name: ToolName,
        model: type[BaseModel],
        handler: Callable[[Any], Any],
        *,
        destructive: bool,
        description: str,
    ) -> None:
        register_tool(
            mcp, kit.app, name, model, handler, description=description, destructive=destructive
        )

    add(
        ToolName.GET_TICKET,
        GetTicketArgs,
        get_ticket,
        destructive=False,
        description="Test-only ticket read.",
    )
    add(
        ToolName.LIST_PROJECT_TICKETS,
        ListTicketsArgs,
        list_tickets,
        destructive=False,
        description="Test-only ticket listing.",
    )
    add(
        ToolName.ADD_INTERNAL_NOTE,
        LooseNoteArgs if is_("late_validation") else NoteArgs,
        add_note,
        destructive=False,
        description="Test-only internal note.",
    )
    add(
        ToolName.CREATE_TASK,
        TaskArgs,
        create_task,
        destructive=is_("create_destructive"),  # DEFECT: a creation advertised as destructive
        description="Test-only task creation.",
    )
    update_model: type[UpdateArgs] = UpdateArgs
    if is_("update_empty_ok"):
        update_model = LooseUpdateArgs
    elif is_("update_expected_only_ok"):
        update_model = LaxUpdateArgs
    add(
        ToolName.GET_PROJECT,
        ProjectArgs,
        get_project,
        destructive=False,
        description="Test-only project read with embedded tickets.",
    )
    add(
        ToolName.UPDATE_WORK_PACKAGE,
        update_model,
        update_ticket,
        destructive=not is_("update_not_destructive"),  # DEFECT: an update that is not flagged
        description="Test-only ticket update.",
    )
    add(
        ToolName.UPDATE_PROJECT,
        RenameProjectArgs,
        update_project,
        destructive=True,
        description="Test-only project rename with embedded tickets.",
    )
    add(
        ToolName.COMPLETE_TASK,
        CompleteArgs,
        complete_task,
        destructive=True,
        description="Test-only two-step completion.",
    )


def install(kit: ToolKit, defect: str | None = None) -> None:
    """Register the samples (with ``defect``) every time the kit builds its server."""

    def register(stack: ToolKit) -> None:
        if defect == "post_outside_runner":
            # This mutant bypasses both the runner and the shared auth wrapper.
            stack.app.policy.authorize_tool = lambda _identity, _tool: None
        register_samples(stack, defect)

    kit.register_extra = register


# ------------------------------------------------------------------ fixtures and cases


def seed_world(fake: FakeITFlow) -> dict[str, Any]:
    """Visible ticket 1 (client 17, project 71) with task 1, and hidden ticket 901 (client 19)."""
    ticket = fake.seed_ticket(
        ticket_id=1,
        ticket_client_id=17,
        ticket_project_id=71,
        ticket_subject="Quarterly firewall review",
        ticket_status=2,
        ticket_assigned_to=1,
        ticket_updated_at="2026-12-01 10:00:00",
    )
    fake.seed_task(task_id=1, task_ticket_id=1, task_name="Review rules")
    fake.seed_task(task_id=2, task_ticket_id=1, task_name="Second task")
    fake.seed_ticket(
        ticket_id=901,
        ticket_client_id=19,
        ticket_project_id=71,
        ticket_subject="Hidden client ticket",
    )
    fake.seed_task(task_id=901, task_ticket_id=901, task_name="Hidden task")
    return ticket


def ensure_world(fake: FakeITFlow) -> dict[str, Any]:
    """``seed_world`` once, whichever read-suite seed function runs first."""
    return fake.rows["tickets"][0] if fake.rows["tickets"] else seed_world(fake)


def _close_ticket(fake: FakeITFlow, _seed: Any) -> None:
    fake.rows["tickets"][0]["ticket_closed_at"] = "2026-12-09 10:00:00"


def _notes(fake: FakeITFlow) -> int:
    return sum(
        "internal evidence" in str(r.get("ticket_reply", "")) for r in fake.rows["ticket_replies"]
    )


def _hidden_ticket(fake: FakeITFlow) -> dict[str, Any]:
    return next(r for r in fake.rows["tickets"] if r["ticket_id"] == 901)


def _hidden_task(fake: FakeITFlow) -> dict[str, Any]:
    return next(r for r in fake.rows["tasks"] if r["task_id"] == 901)


def _state(name: str, **columns: Any) -> HiddenState:
    return HiddenState(name, lambda fake, _seed: _hidden_ticket(fake).update(columns))


TICKET_STATES = (
    _state("closed", ticket_closed_at="2026-12-09 10:00:00"),
    _state("resolved", ticket_resolved_at="2026-12-09 10:00:00"),
    _state("has_contact", ticket_contact_id=5),
)
NA_APPEND = {
    "embedded_seed": "a note or ticket result embeds no other items",
    "satisfied_arguments": "append-only creation: a repeat is a new note",
    "coerced_arguments": "the text is stored verbatim",
}


def note_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "add_internal_note",
        {"ticket_id": 1, "note": "internal evidence", "operation_id": "toolkit-operation-0001"},
        1,
        seed_world,
        lambda fake, _seed: _notes(fake),
        step_endpoints=("ticket_replies/create.php",),
        scope_checks=(("ticket_id", 99999, 901),),
        hidden_states=TICKET_STATES,
        spoof_arguments={"client_id": 17},
        refusals=(
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_close_ticket),
            Refusal("blank_note", ErrorCode.INVALID_INPUT, {"note": ""}, requests=0),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "ticket_reply", "ticket_reply_type"}),),
        client_id=17,
        ref_steps=(0,),
        declared_fields=set(Reply.model_fields),
        not_applicable=NA_APPEND,
        kit=kit,
    )


def task_case(kit: ToolKit) -> MutationCase:
    def seed_existing(fake: FakeITFlow, _seed: Any) -> None:
        fake.seed_task(task_ticket_id=1, task_name="Review firewall rules")

    return MutationCase(
        "create_task",
        {"ticket_id": 1, "name": "Review firewall rules", "operation_id": "toolkit-operation-0001"},
        1,
        seed_world,
        lambda fake, _seed: sum(
            r.get("task_name") == "Review firewall rules" for r in fake.rows["tasks"]
        ),
        step_endpoints=("tasks/create.php",),
        scope_checks=(("ticket_id", 99999, 901),),
        hidden_states=TICKET_STATES[:2],
        refusals=(
            Refusal("duplicate", ErrorCode.CONFLICT, {}, seed=seed_existing),
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_close_ticket),
            Refusal("tag_in_name", ErrorCode.INVALID_INPUT, {"name": "a<b"}, requests=0),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "task_name"}),),
        client_id=17,
        declared_fields=set(Task.model_fields),
        not_applicable={
            **NA_APPEND,
            "ref_steps": "tasks have no field for MCP-REF; reconciled by exact name",
            "satisfied_arguments": "the duplicate-name precheck covers a repeat",
        },
        kit=kit,
    )


def update_case(kit: ToolKit) -> MutationCase:
    return MutationCase(
        "update_work_package",
        {
            "ticket_id": 1,
            "subject": "New subject",
            "expected_updated_at": "2026-12-01 10:00:00",
            "operation_id": "toolkit-operation-0001",
        },
        1,
        seed_world,
        lambda fake, _seed: sum(
            r.get("ticket_subject") == "New subject" for r in fake.rows["tickets"]
        ),
        step_endpoints=("tickets/update.php",),
        scope_checks=(("ticket_id", 99999, 901),),
        hidden_states=TICKET_STATES,
        refusals=(
            Refusal(
                "stale",
                ErrorCode.CONFLICT,
                {"expected_updated_at": "1999-01-01 00:00:00"},
            ),
            Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_close_ticket),
            Refusal("no_fields", ErrorCode.INVALID_INPUT, {"subject": None}, requests=0),
            Refusal(
                "only_expected_updated_at",
                ErrorCode.INVALID_INPUT,
                {"subject": None, "expected_updated_at": "2026-12-01 10:00:00"},
                requests=0,
            ),
        ),
        body_keys=(frozenset({"ticket_id", "client_id", "ticket_subject"}),),
        client_id=17,
        coerced_arguments={"assigned_to": 999},
        satisfied_arguments={},
        unsatisfied_arguments={"assigned_to": 2, "expected_updated_at": None},
        unsatisfied_body_keys=frozenset({"ticket_id", "client_id", "ticket_assigned_to"}),
        mismatch_arguments={"subject": "Another subject"},
        declared_fields=set(Ticket.model_fields),
        is_update=True,
        not_applicable={
            "ref_steps": "the body carries no MCP-REF: reconciled by comparing the fields",
            "embedded_seed": "a ticket result embeds no other items",
        },
        updated_row=lambda fake, _seed: fake.rows["tickets"][0],
        kit=kit,
    )


def project_update_case(kit: ToolKit) -> MutationCase:
    def internal_project(fake: FakeITFlow) -> dict[str, Any]:
        return fake.seed_project(
            project_id=80, project_client_id=0, project_name="Internal ops", project_contact_id=0
        )

    def foreign_tickets(fake: FakeITFlow, _seed: Any) -> None:
        for number, client, subject in (
            (11, 0, "Internal work"),
            (905, 17, "Secret customer firewall"),
            (906, 18, "Secret customer VPN"),
        ):
            fake.seed_ticket(
                ticket_id=number,
                ticket_client_id=client,
                ticket_project_id=80,
                ticket_subject=subject,
                ticket_status=2,
            )

    def hidden_world(fake: FakeITFlow) -> dict[str, Any]:
        project = internal_project(fake)
        fake.seed_project(
            project_id=90, project_client_id=19, project_name="Hidden project", project_contact_id=0
        )
        return project

    return MutationCase(
        "update_project",
        {"project_id": 80, "project_name": "Renamed", "operation_id": "toolkit-operation-0001"},
        1,
        hidden_world,
        lambda fake, _seed: sum(r.get("project_name") == "Renamed" for r in fake.rows["projects"]),
        step_endpoints=("projects/update.php",),
        scope_checks=(
            ("project_id", 99999, 90, {"scopes": {"client_ids": [0], "project_ids": [80]}}),
        ),
        refusals=(
            Refusal("tag_in_name", ErrorCode.INVALID_INPUT, {"project_name": "a<b"}, requests=0),
        ),
        body_keys=(frozenset({"project_id", "client_id", "project_name"}),),
        client_id=0,
        satisfied_arguments={},
        embedded_seed=foreign_tickets,
        embedded_scopes={"client_ids": [0], "project_ids": [80]},
        embedded_hidden_strings=("Secret customer", "firewall", "VPN"),
        embedded_hidden_numbers=(905, 906, 3),
        updated_row=lambda fake, _seed: next(
            r for r in fake.rows["projects"] if r["project_id"] == 80
        ),
        not_applicable={
            "ref_steps": "the body carries no MCP-REF: reconciled by comparing the fields",
            "coerced_arguments": "the name is stored verbatim",
            "hidden_states": "the rename has no state that refuses",
        },
        kit=kit,
    )


def complete_case(kit: ToolKit) -> MutationCase:
    def done(fake: FakeITFlow) -> bool:
        return bool(fake.rows["tasks"][0].get("task_completed_at"))

    return MutationCase(
        "complete_task",
        {"task_id": 1, "note": "internal evidence", "operation_id": "toolkit-operation-0001"},
        2,
        seed_world,
        lambda fake, _seed: _notes(fake) if done(fake) else 0,
        step_endpoints=("ticket_replies/create.php", "tasks/complete.php"),
        effect_after_step=lambda fake, _seed, _applied: 0,
        scope_checks=(("task_id", 99999, 901),),
        hidden_states=(
            *TICKET_STATES[:2],
            HiddenState(
                "task_completed",
                lambda fake, _seed: _hidden_task(fake).update(
                    task_completed_at="2026-12-09 10:00:00"
                ),
            ),
            HiddenState(
                "pending_approval",
                lambda fake, _seed: fake.seed_approval(
                    901, approval_scope="internal", approval_type="specific"
                ),
            ),
        ),
        refusals=(Refusal("closed", ErrorCode.PRECONDITION_FAILED, {}, seed=_close_ticket),),
        body_keys=(
            frozenset({"ticket_id", "client_id", "ticket_reply", "ticket_reply_type"}),
            frozenset({"task_id", "client_id"}),
        ),
        client_id=17,
        ref_steps=(0,),
        foreign_arguments={"task_id": 2},
        satisfied_arguments={},
        declared_fields=set(Task.model_fields) | set(Reply.model_fields),
        not_applicable={
            "embedded_seed": "a task result embeds no other items",
            "coerced_arguments": "no field is stored in another form",
        },
        kit=kit,
    )


def get_ticket_case(kit: ToolKit) -> ReadCase:
    return ReadCase(
        "get_ticket",
        {"ticket_id": 1},
        ensure_world,
        lambda fake: ensure_world(fake) and fake.rows["tickets"][1],
        lambda fake, row: row["ticket_client_id"] == 17,
        set(Ticket.model_fields),
        hidden_arguments={"ticket_id": 901},
        missing_arguments={"ticket_id": 99999},
        spoof_arguments={"client_id": 17},
        not_applicable={"embedded_seed": "a ticket embeds nothing of another client"},
        kit=kit,
    )


def list_case(kit: ToolKit) -> ReadCase:
    def visible(fake: FakeITFlow) -> dict[str, Any]:
        return fake.seed_ticket(
            ticket_id=1,
            ticket_client_id=17,
            ticket_project_id=71,
            ticket_subject="Visible ticket",
            ticket_status=2,
        )

    def hidden(fake: FakeITFlow) -> dict[str, Any]:
        return fake.seed_ticket(
            ticket_id=5,
            ticket_client_id=17,
            ticket_project_id=99,
            ticket_subject="Hidden project ticket",
            ticket_status=2,
        )

    return ReadCase(
        "list_project_tickets",
        {},
        visible,
        hidden,
        lambda _fake, row: row["ticket_id"] == 1,
        set(LIST_FIELDS),
        not_applicable={
            "missing_arguments": "listing",
            "embedded_seed": "list items carry their own scope",
        },
        kit=kit,
    )


def project_case(kit: ToolKit) -> ReadCase:
    def visible(fake: FakeITFlow) -> dict[str, Any]:
        project = fake.seed_project(project_id=71, project_client_id=17, project_name="Visible")
        fake.seed_ticket(
            ticket_id=1, ticket_client_id=17, ticket_project_id=71, ticket_subject="Own ticket"
        )
        return project

    def hidden(fake: FakeITFlow) -> dict[str, Any]:
        return fake.seed_project(project_id=90, project_client_id=19, project_name="Hidden")

    def internal_with_foreign_tickets(fake: FakeITFlow) -> None:
        fake.seed_project(project_id=80, project_client_id=0, project_name="Internal ops")
        fake.seed_ticket(
            ticket_id=11,
            ticket_client_id=0,
            ticket_project_id=80,
            ticket_subject="Internal work",
            ticket_status=2,
        )
        fake.seed_ticket(
            ticket_id=905,
            ticket_client_id=17,
            ticket_project_id=80,
            ticket_subject="Secret customer firewall",
            ticket_status=2,
        )
        fake.seed_ticket(
            ticket_id=906,
            ticket_client_id=18,
            ticket_project_id=80,
            ticket_subject="Secret customer VPN",
            ticket_status=2,
        )

    return ReadCase(
        "get_project",
        {"project_id": 71},
        visible,
        hidden,
        lambda _fake, row: row["project_id"] == 71,
        set(Project.model_fields) | set(Ticket.model_fields) | set(ProjectStats.model_fields),
        hidden_arguments={"project_id": 90},
        missing_arguments={"project_id": 99999},
        embedded_seed=internal_with_foreign_tickets,
        embedded_arguments={"project_id": 80},
        embedded_scopes={"client_ids": [0], "project_ids": [80]},
        embedded_hidden_strings=("Secret customer", "firewall", "VPN"),
        embedded_hidden_numbers=(905, 906, 3),
        kit=kit,
    )


CASES: dict[str, Callable[[ToolKit], Any]] = {
    "add_internal_note": note_case,
    "create_task": task_case,
    "update_work_package": update_case,
    "update_project": project_update_case,
    "complete_task": complete_case,
    "get_ticket": get_ticket_case,
    "list_project_tickets": list_case,
    "get_project": project_case,
}
