-- Esquema de la base del Miautrix ITFlow MCP, 1.11 (rama main).
-- Generado concatenando las migraciones de src/miautrix_itflow_mcp/storage/migrations/.
-- Sin datos: aqui no hay ninguna fila de produccion.
-- user_version esperado tras aplicar todas: 9.

-- ================= 001_initial.sql =================
PRAGMA foreign_keys = ON;
CREATE TABLE operations (
 identity TEXT NOT NULL, operation_id TEXT NOT NULL, tool TEXT NOT NULL,
 payload_hash TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT, error_code TEXT,
 error_message TEXT, retryable INTEGER NOT NULL DEFAULT 0, entity_type TEXT,
 entity_id INTEGER, verification TEXT, warnings_json TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 client_id INTEGER NOT NULL, project_id INTEGER, ticket_id INTEGER,
 PRIMARY KEY(identity, operation_id)
);
CREATE TABLE operation_steps (
 identity TEXT NOT NULL, operation_id TEXT NOT NULL, step_name TEXT NOT NULL,
 status TEXT NOT NULL, entity_id INTEGER, result_json TEXT,
 verified INTEGER NOT NULL DEFAULT 1, warnings_json TEXT,
 PRIMARY KEY(identity, operation_id, step_name),
 FOREIGN KEY(identity, operation_id) REFERENCES operations(identity, operation_id)
);
CREATE TABLE projects_created (project_id INTEGER PRIMARY KEY, created_at TEXT NOT NULL);
CREATE TABLE audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, identity TEXT NOT NULL,
 tool TEXT NOT NULL, operation_id TEXT, payload_hash TEXT, client_id INTEGER,
 project_id INTEGER, ticket_id INTEGER, entity_id INTEGER, outcome TEXT NOT NULL,
 error_code TEXT, correlation_id TEXT, duration_ms INTEGER NOT NULL
);
CREATE INDEX audit_created ON audit(timestamp);

-- ================= 002_meta.sql =================
CREATE TABLE meta (
 key TEXT PRIMARY KEY,
 value BLOB NOT NULL
);

-- ================= 003_audit_key.sql =================
ALTER TABLE audit ADD COLUMN audit_key TEXT;
UPDATE audit SET audit_key='legacy-' || id;
CREATE UNIQUE INDEX audit_key_unique ON audit(audit_key);

-- ================= 004_admin_storage.sql =================
CREATE TABLE identities (
 name TEXT PRIMARY KEY,
 role TEXT NOT NULL,
 token_sha256 TEXT NOT NULL UNIQUE,
 client_ids_json TEXT NOT NULL,
 project_ids_json TEXT,
 ticket_ids_json TEXT,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
);
CREATE TABLE admin_users (
 username TEXT PRIMARY KEY,
 email TEXT NOT NULL,
 password_hash TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
 session_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE mcp_settings (
 key TEXT PRIMARY KEY,
 value_json TEXT NOT NULL
);
CREATE TABLE mcp_secrets (
 key TEXT PRIMARY KEY,
 identity_name TEXT REFERENCES identities(name) ON DELETE CASCADE,
 expires_at TEXT,
 algorithm TEXT NOT NULL,
 version INTEGER NOT NULL,
 key_id TEXT NOT NULL,
 nonce BLOB NOT NULL,
 ciphertext BLOB NOT NULL
);
CREATE TABLE admin_audit (
 id INTEGER PRIMARY KEY,
 timestamp TEXT NOT NULL,
 actor TEXT NOT NULL,
 action TEXT NOT NULL,
 source TEXT NOT NULL,
 detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX admin_audit_timestamp ON admin_audit(timestamp);

-- ================= 005_admin_user_access.sql =================
ALTER TABLE admin_users ADD COLUMN last_login_at TEXT;
ALTER TABLE admin_users ADD COLUMN last_login_source TEXT;
ALTER TABLE admin_users ADD COLUMN last_failed_at TEXT;
ALTER TABLE admin_users ADD COLUMN last_failed_source TEXT;

-- ================= 006_agent_id.sql =================
ALTER TABLE identities ADD COLUMN agent_id TEXT NOT NULL DEFAULT ''
;
UPDATE identities SET agent_id = lower(hex(randomblob(16))) WHERE agent_id = ''
;
CREATE UNIQUE INDEX identities_agent_id ON identities(agent_id)
;
ALTER TABLE audit ADD COLUMN agent_id TEXT
;
CREATE INDEX audit_agent ON audit(agent_id)

-- ================= 007_token_expiry.sql =================
ALTER TABLE identities ADD COLUMN expires_at TEXT
;
CREATE INDEX identities_expires ON identities(expires_at)

-- ================= 008_tool_permissions.sql =================
ALTER TABLE identities ADD COLUMN allowed_tools_json TEXT
;
ALTER TABLE identities ADD COLUMN denied_tools_json TEXT

-- ================= 009_work_claims.sql =================
CREATE TABLE work_claims (
 ticket_id INTEGER PRIMARY KEY,
 identity TEXT NOT NULL,
 agent_id TEXT NOT NULL,
 client_id INTEGER NOT NULL,
 project_id INTEGER,
 claimed_at TEXT NOT NULL,
 expires_at TEXT NOT NULL,
 intent TEXT NOT NULL DEFAULT '',
 handed_over_from TEXT
)
;
CREATE INDEX work_claims_expiry ON work_claims(expires_at)
;
CREATE INDEX work_claims_identity ON work_claims(identity)
