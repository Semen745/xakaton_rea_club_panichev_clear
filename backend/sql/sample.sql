-- Deterministic 200-visit sample view for local debugging
SET search_path TO ilfa, pg_catalog;

CREATE OR REPLACE VIEW sample200_visits_private AS
SELECT *
FROM visits
ORDER BY visit_date, visit_id
LIMIT 200;

CREATE OR REPLACE VIEW sample200_services_private AS
SELECT s.*
FROM services_rendered s
JOIN sample200_visits_private v USING (visit_id);
