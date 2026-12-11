# Instructions for coding agents

Miautrix ITFlow MCP: a Python MCP server that gives AI agents scoped, audited access to ITFlow 26.12.9.

Read before coding: `docs/ARCHITECTURE.md` (code contracts), `docs/API-CONTRACT.md` (ITFlow behaviour, rules C-01 to C-15) and `docs/SECURITY.md`. They are in Spanish; code, identifiers, docstrings and commit messages are in English.

## Boundaries

- Edit only the files your task owns (ARCHITECTURE.md, section 3). Contract modules are frozen. If a contract blocks you or looks wrong, ask the coordinator; do not work around it.
- Never contact a real ITFlow server. Tests use fakes or `httpx.MockTransport`. The owner's only instance is production.
- Never read, copy or create anything under `vault/`. Use obviously fake secrets in tests.
- Do not edit `docs/TASKS.md`, `docs/CHANGELOG.md` or `docs/PROJECT_MANAGEMENT.md`. Put a proposed changelog line in your report.
- Do not add dependencies; ask for them.
- Commit to your own branch only. Do not push, do not rebase, do not switch branches, and never
  merge your branch into `main`: the coordinator does that.
- You SHOULD run `git merge main` into your own branch when the coordinator asks you to, so your
  work is tested against what is already accepted. Resolve the conflicts in your own files; if a
  conflict is in a file you do not own, stop and ask.

## Rules that must hold in every change

- No code path reaches `task_approvals/approve.php`, deletion, archiving, closing, billing or credentials.
- A POST is never retried. If it may have been applied, the outcome is unknown.
- Scope comes from what ITFlow returned, never from tool arguments.
- Nothing from an upstream response body, and no secret, appears in errors or logs.
- Only fields declared in `entities.py` are returned to callers.

## Workflow

```text
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

Commit often: uncommitted work has been lost before in this environment. Write tests for the failure cases, not only for the successful path. Do not weaken or skip a test to make it pass.

Finish with a report containing: what you built, the files changed, the exact test command with its final output, anything unfinished or uncertain, and a proposed changelog line. State failures plainly.
