ALTER TABLE backups
ADD COLUMN archive_id TEXT;

ALTER TABLE backups
ADD COLUMN format_version INTEGER NOT NULL DEFAULT 1
CHECK (format_version > 0);

ALTER TABLE backups
ADD COLUMN purpose TEXT NOT NULL DEFAULT 'manual'
CHECK (purpose IN ('manual', 'migration', 'pre-restore', 'factory-reset'));

ALTER TABLE backups
ADD COLUMN scope TEXT NOT NULL DEFAULT 'full'
CHECK (scope IN ('full', 'platform', 'apps', 'apps-with-data'));

ALTER TABLE backups
ADD COLUMN selected_apps_json TEXT NOT NULL DEFAULT '[]';

ALTER TABLE backups
ADD COLUMN includes_app_data INTEGER NOT NULL DEFAULT 1
CHECK (includes_app_data IN (0, 1));

ALTER TABLE backups
ADD COLUMN protected_until TEXT;

CREATE UNIQUE INDEX backups_archive_id_idx
ON backups(archive_id)
WHERE archive_id IS NOT NULL;

CREATE INDEX backups_protected_until_idx
ON backups(protected_until);

CREATE TABLE archive_imports (
    id INTEGER PRIMARY KEY,
    archive_id TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    archive_name TEXT NOT NULL,
    scope TEXT NOT NULL
        CHECK (scope IN ('full', 'platform', 'apps', 'apps-with-data')),
    status TEXT NOT NULL
        CHECK (status IN ('planned', 'applying', 'completed', 'failed')),
    requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    completed_at TEXT,
    UNIQUE(archive_id, manifest_sha256)
);

CREATE TABLE factory_reset_plans (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    state_generation INTEGER NOT NULL CHECK (state_generation >= 0),
    requested_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'consumed', 'expired', 'cancelled')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    consumed_at TEXT
);

CREATE INDEX factory_reset_plans_status_idx
ON factory_reset_plans(status, expires_at);

CREATE TABLE factory_reset_requests (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    status TEXT NOT NULL
        CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    started_at TEXT,
    completed_at TEXT
);

CREATE INDEX factory_reset_requests_status_idx
ON factory_reset_requests(status, created_at);

CREATE TABLE factory_reset_events (
    id TEXT PRIMARY KEY,
    backup_name TEXT NOT NULL,
    protected_until TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('completed', 'failed')),
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
