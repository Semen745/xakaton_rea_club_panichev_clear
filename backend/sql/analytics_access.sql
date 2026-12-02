-- Least-privilege analytical role (cannot read PII or Bronze visit_raw_private)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ilfa_analytics_reader') THEN
        CREATE ROLE ilfa_analytics_reader NOLOGIN;
    END IF;
END $$;

REVOKE ALL ON SCHEMA ilfa FROM PUBLIC;
GRANT USAGE ON SCHEMA ilfa TO ilfa_analytics_reader;
REVOKE ALL ON ALL TABLES IN SCHEMA ilfa FROM ilfa_analytics_reader;

GRANT SELECT ON
    ilfa.visits_analytics_safe_v,
    ilfa.services_analytics_safe_v,
    ilfa.patient_analytics_mart,
    ilfa.service_associations
TO ilfa_analytics_reader;

GRANT SELECT ON ilfa.patient_channel_flags_v TO ilfa_analytics_reader;
