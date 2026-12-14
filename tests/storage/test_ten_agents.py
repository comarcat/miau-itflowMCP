"""Step 8: ten agents at once (I02, I03, I08, I09), and ERR-066, which this step found.

The roadmap asks for ten agents end to end because that is where assumptions that hold
for one identity fall over. The first thing it found was exactly that: migration 006 gave
``identities.agent_id`` a ``DEFAULT ''`` and a UNIQUE index, but ``import_legacy`` did not
set the column, so the **second** identity of any fresh import collided. Production never
saw it -- its one-way import ran before 006 and the migration backfilled those rows -- but
a new deployment, and above all a rebuild from scratch after a disaster, could not import
more than one agent. That is the recovery path, which is already the project's biggest
risk.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from miautrix_itflow_mcp.config import load_settings
from miautrix_itflow_mcp.models import Role
from miautrix_itflow_mcp.storage import Database
from miautrix_itflow_mcp.storage.admin import AdminStorage

pytestmark = pytest.mark.anyio

KEY = b"0123456789abcdef0123456789abcdef"

# Ten agents with deliberately different shapes: roles across the whole ladder, clients,
# projects, tickets, an empty project list and no list at all.
AGENTS = (
    ("reader-plain", "reader", [0], None, None),
    ("reader-scoped", "reader", [0, 1], [11], None),
    ("exec-project", "executor", [0], [12], None),
    ("exec-ticket", "executor", [0], None, [21]),
    ("exec-both", "executor", [0, 1], [13], [22]),
    ("orch-plain", "orchestrator", [0], None, None),
    ("orch-empty-projects", "orchestrator", [0], [], None),
    ("orch-scoped", "orchestrator", [1], [14], None),
    ("owner-one", "owner", [0], None, None),
    ("owner-two", "owner", [0, 1], [15], [23]),
)


def _identity_file(path: Path) -> None:
    blocks = []
    for name, role, clients, projects, tickets in AGENTS:
        block = [
            "[[identity]]",
            f"name='{name}'",
            f"role='{role}'",
            f"token_sha256='{hashlib.sha256(f'FAKE-token-{name}'.encode()).hexdigest()}'",
            f"client_ids={clients}",
        ]
        if projects is not None:
            block.append(f"project_ids={projects}")
        if tickets is not None:
            block.append(f"ticket_ids={tickets}")
        blocks.append("\n".join(block))
    path.write_text("\n".join(blocks) + "\n", encoding="utf-8")


def _environment(tmp_path: Path, identities: Path) -> dict[str, str]:
    return {
        "ITFLOW_BASE_URL": "https://itflow.example.invalid",
        "ITFLOW_HOST_HEADER": "itflow.example.invalid",
        "ITFLOW_API_KEY": "FAKE-ten-agents-process-key",
        "MCP_IDENTITIES_FILE": str(identities),
        "MCP_STDIO_IDENTITY": "reader-plain",
        "MCP_ALLOWED_CLIENT_IDS": "0,1",
        "MCP_ALLOWED_SOURCES": "10.20.0.0/16",
        "MCP_DB_PATH": str(tmp_path / "ten.sqlite3"),
        "MCP_TRANSPORT": "http",
        "MCP_READ_ONLY": "false",
    }


async def test_a_fresh_import_of_ten_agents_succeeds_and_gives_each_its_own_id(
    tmp_path: Path,
) -> None:
    """ERR-066's regression test. Before the fix this failed on the second agent."""
    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    settings = load_settings(_environment(tmp_path, identities))
    database = Database(settings.db_path)
    await database.start()
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        rows = await database.admin_read(
            lambda db: db.execute("SELECT name,agent_id FROM identities ORDER BY name").fetchall()
        )
        assert len(rows) == len(AGENTS), "the import dropped agents"
        ids = {row[1] for row in rows}
        assert len(ids) == len(AGENTS), "two agents share an id"
        assert all(len(value) == 32 for value in ids), ids
        assert "" not in ids
    finally:
        await database.close()


async def test_the_ten_scopes_survive_the_import_exactly(tmp_path: Path) -> None:
    """I02: ten agents with different scopes, each read back as it was written."""
    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    settings = load_settings(_environment(tmp_path, identities))
    database = Database(settings.db_path)
    await database.start()
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        mapping = await admin.load_identity_mapping()
        loaded = {
            str(entry["name"]): entry  # type: ignore[index]
            for entry in mapping["identity"]  # type: ignore[index,union-attr]
        }
        assert set(loaded) == {name for name, *_ in AGENTS}
        for name, role, clients, projects, tickets in AGENTS:
            entry = loaded[name]
            assert entry["role"] == role, name
            assert entry["client_ids"] == sorted(clients), name
            # None and [] are different and must stay different: an empty project list
            # is the "I claim no project of my own" case ERR-058 turns on.
            assert entry.get("project_ids") == (None if projects is None else projects), name
            assert entry.get("ticket_ids") == (None if tickets is None else tickets), name
    finally:
        await database.close()


async def test_revoking_one_agent_leaves_the_other_nine_authenticating(tmp_path: Path) -> None:
    """I03: a revocation is not a reset."""
    from miautrix_itflow_mcp.config import hash_token
    from miautrix_itflow_mcp.errors import AppError
    from miautrix_itflow_mcp.identity import TokenAuthenticator

    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    environment = _environment(tmp_path, identities)
    settings = load_settings(environment)
    database = Database(settings.db_path)
    await database.start()
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        await admin.revoke_identity("exec-both", "tester", "test")

        mapping = await admin.load_identity_mapping()
        remaining = {
            str(entry["name"])  # type: ignore[index]
            for entry in mapping["identity"]  # type: ignore[index,union-attr]
        }
        assert "exec-both" not in remaining
        assert len(remaining) == len(AGENTS) - 1

        # The nine that are left still authenticate with their own tokens, and the
        # revoked one no longer does.
        reloaded = load_settings({**environment, "MCP_IDENTITIES_FILE": str(identities)})
        surviving = tuple(
            identity for identity in reloaded.identities if identity.name in remaining
        )

        class _Settings:
            identities = surviving
            credentials = tuple(
                credential
                for credential in reloaded.credentials
                if credential.identity_name in remaining
            )

        authenticator = TokenAuthenticator(_Settings())  # type: ignore[arg-type]
        for name, *_ in AGENTS:
            token = f"FAKE-token-{name}"
            assert hash_token(token)
            if name == "exec-both":
                with pytest.raises(AppError):
                    authenticator.authenticate(token)
            else:
                assert authenticator.authenticate(token).name == name
    finally:
        await database.close()


async def test_every_agents_operations_are_attributed_to_it(tmp_path: Path) -> None:
    """I09: an audit row per call, naming the identity and carrying its agent id."""
    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    settings = load_settings(_environment(tmp_path, identities))
    database = Database(settings.db_path)
    await database.start()
    try:
        admin = AdminStorage(database, KEY)
        await admin.import_legacy(settings, identities, None)
        by_name = await database.admin_read(
            lambda db: dict(db.execute("SELECT name,agent_id FROM identities").fetchall())
        )
        for name, *_ in AGENTS:
            await database.audit(
                timestamp="2026-12-14T00:00:00+00:00",
                identity=name,
                tool="get_ticket",
                outcome="allowed",
                duration_ms=1,
                agent_id=by_name[name],
            )
        rows = await database.admin_read(
            lambda db: db.execute("SELECT identity,agent_id FROM audit").fetchall()
        )
        assert len(rows) == len(AGENTS)
        for identity, agent_id in rows:
            assert agent_id == by_name[identity], identity
        assert len({row[1] for row in rows}) == len(AGENTS)
    finally:
        await database.close()


async def test_every_agent_is_confined_to_its_own_scope(tmp_path: Path) -> None:
    """I08: a cross-client or cross-project request is refused for each of the ten."""
    from miautrix_itflow_mcp.models import Scope
    from miautrix_itflow_mcp.policy import DefaultPolicy

    identities = tmp_path / "identities.toml"
    _identity_file(identities)
    settings = load_settings(_environment(tmp_path, identities))

    class _Projects:
        def is_created_by_mcp(self, project_id: int) -> bool:
            del project_id
            return False

    policy = DefaultPolicy(settings, _Projects())
    for identity in settings.identities:
        # A client nobody is allowed is refused for everybody.
        assert not policy.allows(identity, Scope(client_id=99))
        # Its own clients are allowed when it has no narrower list.
        for client_id in identity.client_ids:
            allowed = policy.allows(identity, Scope(client_id=client_id))
            narrowed = identity.project_ids is not None or identity.ticket_ids is not None
            assert allowed or narrowed, identity.name
        # A project it does not name is refused unless it names no project at all.
        if identity.project_ids:
            foreign = max(identity.project_ids) + 100
            assert not policy.allows(
                identity, Scope(client_id=sorted(identity.client_ids)[0], project_id=foreign)
            ), identity.name
    # And no agent may reach another's named project.
    named = {identity.name: identity for identity in settings.identities if identity.project_ids}
    for identity in settings.identities:
        if identity.role is not Role.OWNER and not identity.project_ids:
            continue
        for other_name, other in named.items():
            if other_name == identity.name or not other.project_ids:
                continue
            foreign_project = sorted(other.project_ids)[0]
            if identity.project_ids and foreign_project in identity.project_ids:
                continue
            if not identity.project_ids and identity.ticket_ids is None:
                continue  # unrestricted by design; its ceiling is the client list
            assert not policy.allows(
                identity,
                Scope(client_id=sorted(identity.client_ids)[0], project_id=foreign_project),
            ), f"{identity.name} reached {other_name}'s project"
