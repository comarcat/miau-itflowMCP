# Whole-server acceptance report

## Scope and result

Added whole-job acceptance coverage under `tests/acceptance/test_acceptance.py`. Scenarios use the actual MCP Streamable HTTP application on a loopback Uvicorn listener, configured Bearer identities, MCP SDK calls, direct JSON-RPC calls, the real policy/runner/client/SQLite stack, and only the in-memory `FakeITFlow`.

The fake cannot prove live ITFlow UI behavior, production permissions, Cloudflare behavior from the owner's installation, or real client installation/compatibility. A12 exposed a source defect: updating another client's document returns `internal` (`ITFlow returned an unexpected Document record.`) instead of the same `not_found` result as a missing document; that test remains `xfail(strict=True)` as directed. No source files were changed.

## Acceptance coverage

| Row | Test | What it proves | What owner's UAT must still prove |
| --- | --- | --- | --- |
| A01 | `test_A01_http_bearer_discovery_and_scoped_read` | Bearer-authenticated tools/list and internal project read work through HTTP; ticket URL key is absent. | Real ITFlow connection, credentials, data visibility, and UI. |
| A02 | `test_A02_internal_project_end_to_end_story_covers_A02_to_A09` | Creates an internal project with dates and checks its scope, including an executor limited to one project. | Project appears correctly in the real ITFlow UI. |
| A03 | Same A02–A09 story test | Creates two work packages and ordered tasks. | Real ITFlow WBS and ordering. |
| A04 | Same A02–A09 story test | Updates project dates and checks stored values. | Date mapping and display in installed ITFlow. |
| A05 | Same A02–A09 story test | Writes internal note and work duration; verifies internal reply types and recorded time. | No real agent/contact notification side effects. |
| A06 | Same A02–A09 story test | Records blocker and mapped status. | Installed status IDs and UI state. |
| A07 | Same A02–A09 story test | Pending approval blocks completion; fake owner approval outside MCP permits it. | Human approval workflow and real ITFlow notifications. |
| A08 | Same A02–A09 story test | Creates internal client-0 document and writes its reference into an internal note. | Real document visibility and preservation/version behavior. |
| A09 | Same A02–A09 story test | Project status ticket/task totals agree with fake rows. | Totals agree with real ITFlow UI and native stats. |
| A10 | `test_A10_repeat_and_payload_mismatch_across_mutation_tools` | Replays across project, ticket, note, and document writes do not duplicate; a changed payload conflicts. | Behavior under real upstream races and owner review of records. |
| A11 | `test_A11_lost_write_answer_reconciles_without_reposting` | A lost create-ticket answer reconciles to one stored ticket without a second POST. | Real-network lost-response behavior. |
| A12 | `test_A12_all_published_tools_reject_unauthenticated_and_unauthorized_use`; `test_A12_hidden_document_update_matches_missing` | Every listed tool rejects no-token calls; writes reject reader/read-only access; hidden entities match missing for covered tools; attempted endpoint/method fields are rejected; observed paths stay allowlisted. The hidden-document update case is a strict xfail for the source defect above. | Production identity assignments, installed scopes, and hidden-record behavior in real ITFlow. |
| A13 | `test_A13_every_upstream_endpoint_handles_error_shapes_without_leaking_body` | All 6 read and 13 write endpoints handle HTTP 200 `success: False`, 403, 429, timeout, invalid JSON, and Cloudflare HTML without exposing upstream body text. | Actual upstream and Cloudflare responses. |
| A14 | `test_A14_closure_changes_from_blocked_to_ready_after_work_finishes` | Pending task blocks closure; completing the task and resolving its ticket makes the project ready. | Owner's human closure in the real ITFlow UI. |
| A15 | `test_A15_process_restart_reconciles_write_applied_before_crash` | A real MCP subprocess is killed while the fake has applied a project write; a fresh process on the same SQLite database reconciles without another POST. | Production process/storage recovery and upstream timing. |
| A16 | `test_A16_sdk_and_raw_json_rpc_work_for_each_role` | Official SDK calls and raw JSON-RPC health calls work over Bearer HTTP for reader, executor, orchestrator, and owner. | Declared Claude/Codex/Hermes versions and any client-specific behavior. |
| A17 | `test_A17_concurrent_same_operation_is_applied_once` | Concurrent same-operation package creation yields one upstream write. | Multi-process or multi-host concurrency in deployment. |
| A18 | `test_A18_privacy_notifications_and_audit_redaction` | No customer-contact event; foreign text/access key absent from output, logs, and SQLite; audit rows contain no evidence, Bearer token, or API key. | Real notification effects and production log/database handling. |

## Checks

- `uv run pytest tests/acceptance -q` — **11 passed, 1 xfailed in 19.91s** (under the 90-second acceptance limit).
- `uv run pytest` — **910 passed, 4 skipped, 1 xfailed in 119.20s**. The xfail is the A12 hidden-document update scope defect above.
- `uv run ruff check .` — **All checks passed!**
- `uv run ruff format --check .` — **64 files already formatted**.
- `uv run mypy` — **Success: no issues found in 22 source files**.

## Changelog proposal

“Added whole-server acceptance scenarios against the fake ITFlow service.”
