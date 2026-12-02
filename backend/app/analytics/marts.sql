-- Stage 2 Analytics Core (replaces Loginom): LTV, RFM quintiles, 5 business segments
-- Runs in <1s inside PostgreSQL 17. Uses strictly line_total / total_visit_sum > 0 for avg_check.
SET search_path TO ilfa, pg_catalog;

WITH ref_date AS (
    SELECT COALESCE(MAX(visit_date), CURRENT_DATE) AS as_of_date FROM visits
),
patient_stats AS (
    SELECT
        p.patient_id,
        p.gender,
        COUNT(v.visit_id)::int AS total_visits,
        COUNT(v.visit_id) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0)::int AS paid_visits,
        COUNT(v.visit_id) FILTER (WHERE v.services_count = 0)::int AS empty_visits,
        COALESCE(SUM(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN v.total_visit_sum ELSE 0 END), 0)::numeric(12,2) AS ltv_actual,
        CASE
            WHEN COUNT(v.visit_id) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0) > 0 THEN
                ROUND(
                    SUM(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN v.total_visit_sum ELSE 0 END)
                    / COUNT(v.visit_id) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0),
                    2
                )
            ELSE NULL
        END AS avg_check,
        (
            (SELECT as_of_date FROM ref_date)
            - COALESCE(
                MAX(v.visit_date) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0),
                MAX(v.visit_date)
            )
        )::int AS recency_days,
        GREATEST(
            ((SELECT as_of_date FROM ref_date) - MIN(v.visit_date))::numeric,
            30.0
        ) AS tenure_days
    FROM patients p
    LEFT JOIN visits v USING (patient_id)
    GROUP BY p.patient_id, p.gender
),
ltv_calc AS (
    SELECT
        ps.*,
        -- Conditional annualized LTV (capped gently to avoid single-day extrapolation spikes)
        ROUND(
            LEAST(ps.ltv_actual * (365.0 / GREATEST(ps.tenure_days, 90.0)), ps.ltv_actual * 4.0),
            2
        )::numeric(12,2) AS ltv_conditional
    FROM patient_stats ps
),
rfm_scored AS (
    SELECT
        lc.*,
        CASE WHEN lc.recency_days IS NULL THEN 1
             ELSE (6 - NTILE(5) OVER (ORDER BY COALESCE(lc.recency_days, 9999) ASC))
        END AS r_score,
        NTILE(5) OVER (ORDER BY lc.paid_visits ASC, lc.total_visits ASC) AS f_score,
        NTILE(5) OVER (ORDER BY lc.ltv_actual ASC) AS m_score
    FROM ltv_calc lc
)
INSERT INTO patient_analytics_mart (
    patient_id, total_visits, paid_visits, empty_visits,
    ltv_actual, ltv_conditional, avg_check, recency_days,
    rfm_code, business_segment, updated_at
)
SELECT
    patient_id,
    total_visits,
    paid_visits,
    empty_visits,
    ltv_actual,
    ltv_conditional,
    avg_check,
    recency_days,
    'R' || r_score || 'F' || f_score || 'M' || m_score AS rfm_code,
    ilfa.rfm_business_segment(r_score, m_score, paid_visits, recency_days) AS business_segment,
    now()
FROM rfm_scored
ON CONFLICT (patient_id) DO UPDATE SET
    total_visits = EXCLUDED.total_visits,
    paid_visits = EXCLUDED.paid_visits,
    empty_visits = EXCLUDED.empty_visits,
    ltv_actual = EXCLUDED.ltv_actual,
    ltv_conditional = EXCLUDED.ltv_conditional,
    avg_check = EXCLUDED.avg_check,
    recency_days = EXCLUDED.recency_days,
    rfm_code = EXCLUDED.rfm_code,
    business_segment = EXCLUDED.business_segment,
    updated_at = now();
