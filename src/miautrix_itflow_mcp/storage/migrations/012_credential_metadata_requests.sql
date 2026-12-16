CREATE TABLE credential_metadata_requests (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 identity_name TEXT NOT NULL,
 agent_id TEXT NOT NULL,
 credential_id INTEGER NOT NULL CHECK (credential_id > 0),
 status TEXT NOT NULL CHECK (status IN ('pending','denied')) DEFAULT 'pending',
 created_at TEXT NOT NULL,
 decided_at TEXT,
 UNIQUE(agent_id,credential_id)
)
;
ALTER TABLE identities ADD COLUMN allowed_credential_scopes_json TEXT;
CREATE INDEX credential_metadata_requests_status ON credential_metadata_requests(status,created_at)
;
