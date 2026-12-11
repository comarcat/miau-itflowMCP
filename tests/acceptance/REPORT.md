# Whole-server acceptance report

## Scope and result

Added whole-job acceptance coverage under `tests/acceptance/test_acceptance.py`. Scenarios use the actual MCP Streamable HTTP application on a loopback Uvicorn listener, configured Bearer identities, MCP SDK calls, direct JSON-RPC calls, the real policy/runner/client/SQLite stack, and only the in-memory `FakeITFlow`.

The fake cannot prove live ITFlow UI behavior, production permissions, Cloudflare behavior from the owner's installation, or real client installation/compatibility. The A12 hidden-document case now seeds a valid document row and verifies the entire hidden result equals the missing result after normalizing `operation_id`; a separate malformed-project-row case verifies sanitized `internal`. No source files were changed.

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
| A10 | `test_A10_repeat_and_payload_mismatch_across_mutation_tools` | Replays across project, ticket, note, document, and two-step task completion do not duplicate; changed payloads conflict. | Behavior under real upstream races and owner review of records. |
| A11 | `test_A11_lost_write_answer_reconciles_without_reposting` | Lost answers at either `complete_task` step reconcile with exactly one request to each endpoint and one evidence note. | Real-network lost-response behavior. |
| A12 | `test_A12_all_published_tools_reject_unauthenticated_and_unauthorized_use`; `test_A12_hidden_document_update_matches_missing`; `test_A12_malformed_entity_row_is_internal_without_echoing_content` | Every listed tool rejects no-token calls; writes reject reader/read-only access; hidden entities match missing across all scoped lookups and writes with full-result comparison; exceptions are enumerated; malformed entity content is not exposed; attempted endpoint/method fields are rejected; observed paths stay allowlisted. | Production identity assignments, installed scopes, and hidden-record behavior in real ITFlow. |
| A13 | `test_A13_every_upstream_endpoint_handles_error_shapes_without_leaking_body` | All 6 read and 13 write endpoints handle HTTP 200 `success: False`, 403, 429, timeout, invalid JSON, and Cloudflare HTML without exposing upstream body text. | Actual upstream and Cloudflare responses. |
| A14 | `test_A14_closure_changes_from_blocked_to_ready_after_work_finishes` | Pending task blocks closure; completing the task and resolving its ticket makes the project ready. | Owner's human closure in the real ITFlow UI. |
| A15 | `test_A15_process_restart_reconciles_write_applied_before_crash` | A real MCP subprocess is killed while the fake has applied a project write; a fresh process on the same SQLite database reconciles without another POST. | Production process/storage recovery and upstream timing. |
| A16 | `test_A16_sdk_and_raw_json_rpc_work_for_each_role` | Official SDK calls and raw JSON-RPC health calls work over Bearer HTTP for reader, executor, orchestrator, and owner. | Declared Claude/Codex/Hermes versions and any client-specific behavior. |
| A17 | `test_A17_concurrent_same_operation_is_applied_once` | Concurrent same-operation package creation yields one upstream write. | Multi-process or multi-host concurrency in deployment. |
| A18 | `test_A18_privacy_notifications_and_audit_redaction`; end of A02–A09 story | No customer-contact event; story texts, foreign text/access key, Bearer tokens, and API key are absent from logs and audit rows; one audit row is written per story call. Entity result text needed for operation replay is retained in SQLite as described below. | Real notification effects and production log/database handling. |

## Replay data retained in SQLite

The A02–A09 story checks both `operations.result_json` and `operation_steps.result_json`, along with the audit table. Both result columns contain these exact story strings: “Acceptance internal project”, “Acceptance work package 1”, “Acceptance work package 2”, “Discovery Prepare”, “Discovery Review”, “Delivery Prepare”, “Delivery Review”, “Reviewed internal scope”, “Completed acceptance review”, “Waiting for owner review”, “Delivery cannot finish”, “Owner approves the gate”, “Acceptance handoff”, “Internal handoff document”, and “Internal handoff document ID 1”. “Acceptance evidence” is not retained; the document Markdown body is not persisted, though its phrase appears in the linked internal note result. These operation and step result rows remain until their SQLite database is removed; there is no row TTL in the schema. Bearer tokens, API key, story texts in logs, and story texts in audit rows are absent.

## Checks

- `uv run pytest tests/acceptance -q` — **14 passed in 25.76s** (under the 90-second acceptance limit).
- `uv run pytest` — **921 passed, 4 skipped in 134.56s**.
- `uv run ruff check .` — **All checks passed!**
- `uv run ruff format --check .` — **64 files already formatted**.
- `uv run mypy` — **Success: no issues found in 22 source files**.

## Changelog proposal

“Added whole-server acceptance scenarios against the fake ITFlow service.”
