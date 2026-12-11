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
