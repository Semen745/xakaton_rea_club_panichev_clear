SET LOCAL search_path TO ilfa, pg_catalog;

ALTER TABLE communications_cache ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS comm_cache_revision_uidx
    ON communications_cache (patient_id, trigger_code, tone_style,
                             COALESCE(last_visit_date, DATE '1900-01-01'), visit_version, revision);
DROP INDEX IF EXISTS ilfa.comm_cache_version_uidx;
