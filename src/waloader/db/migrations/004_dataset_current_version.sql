CREATE TRIGGER dataset_concepts_current_version_update
BEFORE UPDATE OF current_version ON dataset_concepts
WHEN NEW.current_version IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM dataset_versions
    WHERE concept_id = NEW.id AND version_number = NEW.current_version
)
BEGIN
    SELECT RAISE(ABORT, 'dataset version does not belong to concept');
END;
