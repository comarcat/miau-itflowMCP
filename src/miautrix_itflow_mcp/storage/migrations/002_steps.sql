ALTER TABLE operations ADD COLUMN client_id INTEGER;
ALTER TABLE operations ADD COLUMN project_id INTEGER;
ALTER TABLE operations ADD COLUMN ticket_id INTEGER;
UPDATE operation_steps SET status='attempting' WHERE status='pending';
