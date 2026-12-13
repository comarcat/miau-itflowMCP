ALTER TABLE admin_users ADD COLUMN last_login_at TEXT;
ALTER TABLE admin_users ADD COLUMN last_login_source TEXT;
ALTER TABLE admin_users ADD COLUMN last_failed_at TEXT;
ALTER TABLE admin_users ADD COLUMN last_failed_source TEXT;
