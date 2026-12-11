# Task 2.3 delivery report

## Work delivered

Implemented and registered `list_tasks`, `create_task`, `update_task`, `complete_task`, `request_approval`, `get_approval_status`, and `prepare_project_closure` in `src/miautrix_itflow_mcp/tools/tasks.py`. Added integration coverage under `tests/tasks/test_tasks.py` using the real client, runner, policy, SQLite storage, MCP SDK client, fake ITFlow, and shared `run_mutation_suite` / `run_read_suite` checks. The completion evidence step now verifies every submitted note field and returns fixed field warnings if ITFlow stores a different value. Approval warnings are generic and never expose the response's `emailed` value; the tests confirm fake responses email 0 for approver 1 (API key owner) and 1 for approver 2, with the same warning in both cases.

The read-only PHP review agrees with the coordinator: `api/v1/task_approvals/create.php` lines 76 and 82 suppress notification when the required agent is the API key's session user, and `functions/ticket.php` line 1567 excludes that same user from the email recipient. The MCP cannot identify API key ownership, so it always returns the generic warning: “Tell the owner that this approval is waiting: ITFlow may not notify them. It can only be approved in the ITFlow UI.”

## Files changed

- `src/miautrix_itflow_mcp/tools/tasks.py`
- `tests/tasks/test_tasks.py`
- `tests/tasks/REPORT.md`

## Checks

- `uv run pytest tests/tasks -q` — **36 passed**.
- `uv run pytest` — **716 passed, 1 failed, 4 skipped**. The sole failure is the acknowledged `tests/server/test_stdio.py::test_stdio_subprocess_lists_and_calls_health_tool`, which still expects only `itflow_health` after tools were added.
- `uv run ruff check .` — **All checks passed!**
- `uv run ruff format --check .` — **55 files already formatted**.
- `uv run mypy` — **Success: no issues found in 19 source files**.

The strengthened shared test kit passes for all four mutation tools and all three read tools. Mutation cases now include explicit embedded-data rationales, `update_task` supplies its `updated_row`, and `complete_task` declares its MCP-REF evidence-note step.

Fifteen deliberate mutations were applied individually and restored; each was killed by the listed targeted test:

| Mutant | Failing test |
| --- | --- |
| Closure ignores declined approval | `test_A03_prepare_project_closure_declined_approval_blocks` |
| Closure ticket limit removed | `test_A03_prepare_project_closure_enforces_ticket_limit` |
| `can_complete` ignores pending approval | `test_A03_approval_status_pending_blocks_completion` |
| Update allows completed task | `test_A03_update_task_completed_task_and_missing_fields_are_refused` |
| Update allows no fields | `test_A03_update_task_completed_task_and_missing_fields_are_refused` |
| Create body omits estimate | `test_A03_create_task_shared_mutation_suite` |
| Any approver accepted in equal-pending match | `test_A03_equal_pending_approval_must_match_configured_approver` |
| Create name comparison is case-insensitive | `test_A03_create_task_duplicate_name_comparison_is_case_sensitive` |
| Duplicate evidence-note reconciliation check removed | `test_A03_complete_task_reconcile_rejects_duplicate_evidence_notes` |
| Duplicate task-name reconciliation check removed | `test_A03_create_task_reconcile_rejects_duplicate_name_matches` |
| Complete prepare approval gate removed | `test_A03_complete_task_refuses_pending_or_declined_gate_before_post[asyncio-pending]` |
| Complete precheck approval gate removed | `test_A03_complete_task_rechecks_gate_before_first_step` |
| Approval request precheck removed | `test_A03_request_approval_rechecks_equal_pending_before_post` |
| Update precheck completion gate removed | `test_A03_update_task_rechecks_completion_before_post` |
| Completion refusal after evidence note not handled honestly | `test_A03_complete_refusal_after_evidence_note_does_not_repeat_note` |

## Remaining items and changelog proposal

The full suite retains the known stdio tool-list failure described above; no files outside the task ownership were changed to address it. Proposed changelog line: “Added safe task management, approval gate, and permission-aware project closure tools.”
