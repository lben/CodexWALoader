ALTER TABLE app_versions
ADD COLUMN environment_json TEXT NOT NULL DEFAULT '{}';
