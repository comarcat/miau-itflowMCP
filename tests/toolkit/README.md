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
  `satisfied_arguments`, `coerced_arguments` (values ITFlow changes: result must be pending).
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
