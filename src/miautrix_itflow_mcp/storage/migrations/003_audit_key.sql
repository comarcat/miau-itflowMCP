ALTER TABLE audit ADD COLUMN audit_key TEXT;
UPDATE audit SET audit_key='legacy-' || id;
CREATE UNIQUE INDEX audit_key_unique ON audit(audit_key);
