-- Patient features as of cutoff_date and outcomes over horizon_days.
-- Unqualified tables use the application's ilfa search path or the demo session's temporary tables.
-- Parameterized by %(cutoff_date)s :: date and %(split_name)s :: text
WITH past_visits AS (
    SELECT
        v.patient_id,
        v.visit_id,
        v.visit_date,
        COALESCE(v.total_visit_sum, 0) AS visit_sum,
        (COALESCE(v.total_visit_sum, 0) > 0)::int AS is_paid,
        (v.services_count = 0)::int AS is_empty,
        (v.empty_reason_code IN ('NO_SHOW', 'CANCELLED_OR_RESCHEDULED'))::int AS is_cancel_or_noshow,
        LAG(v.visit_date) OVER (PARTITION BY v.patient_id ORDER BY v.visit_date, v.visit_id) AS prev_date
    FROM visits v
    WHERE v.visit_date <= %(cutoff_date)s
),
distinct_days AS (
    SELECT
        patient_id,
        visit_date,
        LAG(visit_date) OVER (PARTITION BY patient_id ORDER BY visit_date) AS prev_day
    FROM (
        SELECT DISTINCT patient_id, visit_date
        FROM past_visits
        WHERE is_paid = 1
    ) d
),
gap_stats AS (
    SELECT
        patient_id,
        COUNT(*)::int AS distinct_paid_days,
        COALESCE(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY (visit_date - prev_day)) FILTER (WHERE prev_day IS NOT NULL), 0)::float AS median_gap_days
    FROM distinct_days
    GROUP BY patient_id
),
visit_agg AS (
    SELECT
        patient_id,
        COUNT(*)::int AS total_visits_cut,
        SUM(is_paid)::int AS paid_visits_cnt,
        SUM(is_empty)::int AS empty_visits_cnt,
        ROUND(SUM(is_empty)::numeric / NULLIF(COUNT(*), 0), 4) AS empty_visit_ratio,
        SUM(is_cancel_or_noshow)::int AS noshow_cancel_cnt,
        (%(cutoff_date)s::date - COALESCE(MAX(CASE WHEN is_paid = 1 THEN visit_date END), MAX(visit_date)))::int AS recency_days_paid,
        (%(cutoff_date)s::date - MIN(visit_date))::int AS tenure_days,
        SUM(CASE WHEN is_paid = 1 THEN visit_sum ELSE 0 END)::numeric(12,2) AS ltv_actual_cut,
        COALESCE(ROUND(SUM(CASE WHEN is_paid = 1 THEN visit_sum ELSE 0 END) / NULLIF(SUM(is_paid), 0), 2), 0) AS avg_paid_check,
        MAX(visit_sum)::numeric(12,2) AS max_paid_check,
        COALESCE((ARRAY_AGG(visit_sum ORDER BY visit_date DESC, visit_id DESC)
                 FILTER (WHERE is_paid = 1))[1], 0) AS last_paid_check,
        COALESCE(AVG(visit_date - prev_date), 0)::numeric(10,2) AS avg_interval_days,
        SUM(CASE WHEN is_paid = 1 AND visit_date > %(cutoff_date)s::date - 90 THEN 1 ELSE 0 END)::int AS paid_90d,
        SUM(CASE WHEN is_paid = 1 AND visit_date <= %(cutoff_date)s::date - 90 AND visit_date > %(cutoff_date)s::date - 180 THEN 1 ELSE 0 END)::int AS paid_prev_90d,
        (ARRAY_AGG(is_empty ORDER BY visit_date DESC, visit_id DESC))[1]::int AS last_visit_was_empty
    FROM past_visits
    GROUP BY patient_id
),
service_agg AS (
    SELECT
        s.patient_id,
        COUNT(DISTINCT s.service_category)::int AS distinct_categories_cnt,
        COUNT(DISTINCT s.doctor_name)::int AS distinct_doctors_cnt,
        (ARRAY_AGG(s.service_category ORDER BY s.visit_date DESC, s.line_total DESC))[1] AS last_service_category,
        (ARRAY_AGG(s.service_subcategory ORDER BY s.visit_date DESC, s.line_total DESC))[1] AS last_service_subcategory,
        BOOL_OR(s.service_category = 'Детская стоматология'
                OR s.service_subcategory = 'Ортодонтия / Детская аппаратура')::int AS has_kids_profile_flag,
        BOOL_OR(s.service_subcategory IN ('Ортодонтия / Старт лечения', 'Ортодонтия / Активация и контроль'))::int AS active_ortho_flag,
        (BOOL_OR(s.service_subcategory = 'Имплантация и костная пластика / Установка импланта')
         AND NOT BOOL_OR(s.service_subcategory = 'Ортопедия / Постоянная конструкция'))::int AS unfinished_implant_flag
    FROM services_rendered s
    WHERE s.visit_date <= %(cutoff_date)s
      AND s.service_category NOT IN ('Прочее и материалы', 'Анестезия и седация')
    GROUP BY s.patient_id
),
future_targets AS (
    SELECT
        v.patient_id,
        SUM(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN v.total_visit_sum ELSE 0 END)::numeric(12,2) AS future_spend,
        MAX(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN 1 ELSE 0 END)::int AS returned_paid
    FROM visits v
    WHERE v.visit_date > %(cutoff_date)s
      AND v.visit_date <= %(cutoff_date)s::date + %(horizon_days)s::integer
    GROUP BY v.patient_id
)
SELECT
    %(split_name)s::text AS split_name,
    %(cutoff_date)s::date AS cutoff_date,
    va.patient_id,
    va.total_visits_cut,
    va.paid_visits_cnt,
    va.empty_visits_cnt,
    va.empty_visit_ratio,
    va.noshow_cancel_cnt,
    va.recency_days_paid,
    va.tenure_days,
    va.ltv_actual_cut,
    va.avg_paid_check,
    va.max_paid_check,
    va.last_paid_check,
    va.avg_interval_days,
    COALESCE(gs.median_gap_days, 0)::float AS median_gap_days,
    COALESCE(ROUND(va.recency_days_paid / NULLIF(COALESCE(NULLIF(gs.median_gap_days, 0), va.avg_interval_days::float), 0)::numeric, 3), 0)::float AS recency_to_interval_ratio,
    ROUND(va.paid_90d::numeric / (va.paid_prev_90d + 1), 3)::float AS visits_trend_90_vs_prev90,
    va.last_visit_was_empty,
    COALESCE(sa.distinct_categories_cnt, 0) AS distinct_categories_cnt,
    COALESCE(sa.distinct_doctors_cnt, 0) AS distinct_doctors_cnt,
    COALESCE(sa.last_service_category, 'Нет услуг') AS last_service_category,
    COALESCE(sa.last_service_subcategory, 'Нет услуг') AS last_service_subcategory,
    COALESCE(sa.has_kids_profile_flag, 0) AS has_kids_profile_flag,
    COALESCE(sa.active_ortho_flag, 0) AS active_ortho_flag,
    COALESCE(sa.unfinished_implant_flag, 0) AS unfinished_implant_flag,
    CASE WHEN COALESCE(ft.returned_paid, 0) = 1 THEN 0 ELSE 1 END AS y_churn,
    COALESCE(ft.future_spend, 0)::float AS y_future_spend
FROM visit_agg va
LEFT JOIN gap_stats gs USING (patient_id)
LEFT JOIN service_agg sa USING (patient_id)
LEFT JOIN future_targets ft USING (patient_id)
ORDER BY va.patient_id;
