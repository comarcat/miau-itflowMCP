ALTER TABLE identities ADD COLUMN expires_at TEXT
;
CREATE INDEX identities_expires ON identities(expires_at)
