ALTER TABLE runtime_processes
ADD COLUMN health_failure_count INTEGER NOT NULL DEFAULT 0
CHECK (health_failure_count >= 0);

ALTER TABLE runtime_processes
ADD COLUMN last_health_check_at TEXT;

CREATE INDEX runtime_processes_health_due_idx
ON runtime_processes(observed_state, last_health_check_at);
