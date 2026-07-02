CREATE TABLE dependency_approvals (
    normalized_name TEXT PRIMARY KEY,
    approved_by INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    approved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
