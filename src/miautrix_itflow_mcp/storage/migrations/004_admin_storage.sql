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
