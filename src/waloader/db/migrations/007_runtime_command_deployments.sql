ALTER TABLE deployments
ADD COLUMN runtime_command_id INTEGER
REFERENCES runtime_commands(id) ON DELETE SET NULL;

CREATE UNIQUE INDEX deployments_runtime_command_idx
ON deployments(runtime_command_id)
WHERE runtime_command_id IS NOT NULL;
