# Tool test kit

`ToolKit` wires the real settings, ITFlow client, SQLite, policy, runner, MCP server and SDK
client around one `FakeITFlow`. `await kit.reopen()` restarts everything on the same database
and fake. `kit.override(role=..., read_only=..., scopes=..., allowed_client_ids=...,
allowed_project_ids=...)` changes the settings for a block and restores them. Client `0`
(internal) can be in every list. `kit.mark_project_created(id)` records a project as created by
the MCP. `ToolKit(discover=False)` skips the real tool modules (the self-test registers samples).
`kit.call(tool, **args)` returns a `ToolResult` and validates it against the published schema.
Default identity scopes: clients 17 and 18, projects 1/71/72, tickets 1/701/702.

## Mutation module

```python
async def test_add_note(tmp_path):
    async with ToolKit(tmp_path, role="orchestrator") as kit:
        await run_mutation_suite(CASE(kit))  # or parametrise: mutation_checks(case)
```

`run_mutation_suite(case, kit, only=None)` runs every check from an empty fake with a fresh
operation id; `only="lost_after"` (or `"lost_after:1"`) runs one. The case is a `MutationCase`:

- Always: `tool`, `arguments` (valid, with `operation_id`), `posts`, `seed(fake)`,
  `effect(fake, seed) -> int` (effects found; exactly 1 expected, a duplicate fails),
  `step_endpoints` (one per step, `len == posts`; steps sharing an endpoint are told apart by
  index), `effect_after_step(fake, seed, applied)` for multi-step tools.
- Must be supplied or declared in `not_applicable={field: reason}`: `scope_checks`
  `(argument, missing_value, hidden_value[, overrides])` (the seed must create the hidden
  entity), `hidden_states` (`HiddenState`: closed, resolved, contact, completed, stale
  `expected_updated_at`, pending approval: the hidden entity must still answer like a missing
  one), `refusals` (`Refusal(name, code, arguments, seed, requests)`), `body_keys` (exact POST
  keys per step), `client_id`, `ref_steps` (creations that reconcile by `MCP-REF`),
  `satisfied_arguments`, `coerced_arguments` (values ITFlow changes: result must be pending),
  `embedded_seed(fake, seed)` with `embedded_scopes`, `embedded_hidden_strings` and
  `embedded_hidden_numbers` (items of another client held by the target or its project: none
  of their texts, ids or totals may appear in the first result, the replay, an already
  satisfied repeat or the retry after a lost answer; required for every tool that returns a
  project or a ticket, `not_applicable` only with a reason).
- `ref_steps` cannot be `not_applicable` when a step's POST body contains `MCP-REF` (the
  `ref_declared` check runs the tool and looks). `foreign_arguments` lets the reconcile-foreign
  check use another entity when the same arguments would already be satisfied.
- `updated_row(fake, seed)`: the row of the entity the tool updates. Required, with no way to
  opt out, when the tool's input schema has `expected_updated_at`: the kit stamps the row and
  checks `expected_right` (the right value works), `expected_stale` (conflict, no POST),
  `expected_lost` (right value, answer lost after the commit, same operation repeated: ok,
  one POST per step, although `updated_at` moved), `expected_hidden` (stale value on a hidden
  entity answers like a missing one; needs `scope_checks`) and `expected_race` (the entity is
  changed right after the tool's first read: conflict, no POST, so the check must be repeated
  in the precheck against a fresh read). The fake sets the `*_updated_at` column on every
  write as MySQL `ON UPDATE current_timestamp()` does (`fakes_selftest` checks it).
- Annotations: every case checks `readOnlyHint` false and `destructiveHint` equal to
  `tests/toolkit/annotations.py`, one table for all 26 tools (reads: `readOnlyHint` true, never
  destructive). ARCHITECTURE.md does not state the destructive hint of any tool, so the table
  follows the rule written in `register_tool` and leaves `apply_project_template` unchecked.
- Optional: `spoof_arguments` (a `client_id` that must not widen scope), `unsatisfied_arguments`,
  `unsatisfied_posts`, `unsatisfied_body_keys`, `mismatch_arguments`, `declared_fields`
  (allowed keys in `data`), `reconciliation_supported=False` (then `outcome_unknown` is the only
  accepted retry), `is_update=True` (requires refusals `no_fields` and `only_expected_updated_at`,
  both invalid_input with `requests=0`).

Covered: roles from `MUTATION_MIN_ROLE`, read_only, replay (no request at all), replay after
restart, payload mismatch, a held overlap and overlapping retries, out of scope equals missing
(with and without spoofing and in every hidden state), refusals and text safety of errors and
warnings, request bodies, already satisfied, only what changed, definitive rejection (400,
`success: "False"`, 403) at each step, 429, connect timeout, lost response before and after the
write at each step, restart, a success answer that stored nothing, each sent field altered in
turn, coercion, reconcile that must ignore another operation, no customer contact, filtered
output.

## Read module

`run_read_suite(ReadCase(...), kit)`: `tool`, `arguments`, `seed_visible`, `seed_hidden`,
`visible_effect`, `declared_fields`, `hidden_arguments`, `missing_arguments` (or
`not_applicable={"missing_arguments": "listing"}`), `spoof_arguments`, `privacy_markers`, and
for containers `embedded_seed`, `embedded_arguments`, `embedded_scopes`,
`embedded_hidden_strings`, `embedded_hidden_numbers` (or `not_applicable["embedded_seed"]`).
Secrets are planted in the fake (`ticket_url_key`, client notes) and searched in the whole
output, values included.

## Not covered: test it yourself

Validation rules (lengths, dates, enums), the exact text of your errors, descriptions and
schemas, what your `data` contains beyond keys, HTML and `MCP-REF` placement, retry of a crash
between reservation and POST, a tool-specific refusal not listed in `refusals`, approvals and
templates, real network faults beyond the fake's, and anything ITFlow does that the fake does
not model (check the PHP). `ToolResult.warnings` is checked only when the model has it.
