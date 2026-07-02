ALTER TABLE app_users
ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 1 CHECK (auth_version > 0);

CREATE INDEX app_users_app_active_idx
ON app_users(app_id, active, deleted_at);

CREATE INDEX notifications_app_status_idx
ON notifications(app_id, status, sent_at);
