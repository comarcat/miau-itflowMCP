ALTER TABLE identities ADD COLUMN agent_id TEXT NOT NULL DEFAULT ''
;
UPDATE identities SET agent_id = lower(hex(randomblob(16))) WHERE agent_id = ''
;
CREATE UNIQUE INDEX identities_agent_id ON identities(agent_id)
;
ALTER TABLE audit ADD COLUMN agent_id TEXT
;
CREATE INDEX audit_agent ON audit(agent_id)
