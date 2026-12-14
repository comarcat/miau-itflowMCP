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
