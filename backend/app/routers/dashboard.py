"""Dashboard endpoints: GET /api/dashboard/overview and GET /api/dashboard/portfolio."""
from datetime import date
from psycopg.types.json import Json
from fastapi import APIRouter, Query

from ..analytics.associations import transition_rules
from ..analytics.executive import report
from ..analytics.scope import apply_active_data_scope
from ..db import connect
from ..analytics.journeys import Journey, journey_overview
from ..etl.classify import CATEGORIES
from ..ml.metrics import current_metrics

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/metrics")
def dashboard_metrics():
    with connect() as db, db.cursor() as cur:
        return current_metrics(cur)


@router.get("/journey")
def dashboard_journey(journey: Journey):
    with connect() as db, db.cursor() as cur:
        apply_active_data_scope(cur)
        return journey_overview(cur, journey)


@router.get("/overview")
def dashboard_overview(
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
    category: str | None = Query(default=None),
):
    with connect() as db, db.cursor() as cur:
        mode, mixed, _ = apply_active_data_scope(cur)
        params = {}
        date_conds = ["1=1"]
        if date_from:
            date_conds.append("v.visit_date >= %(date_from)s")
            params["date_from"] = date_from
        if date_to:
            date_conds.append("v.visit_date <= %(date_to)s")
            params["date_to"] = date_to
        date_where = " AND ".join(date_conds)

        if category:
            params["category"] = category
            kpi = cur.execute(
                f"""SELECT
                    COALESCE(SUM(s.line_total), 0)::float AS total_revenue,
                    COUNT(DISTINCT s.visit_id)::int AS total_visits,
                    COUNT(DISTINCT s.visit_id) FILTER (WHERE s.line_total > 0)::int AS paid_visits,
                    0::int AS empty_visits,
                    COUNT(DISTINCT s.patient_id)::int AS unique_patients
                FROM services_rendered s
                JOIN visits v USING (visit_id)
                WHERE {date_where} AND s.service_category = %(category)s""",
                params,
            ).fetchone()

            monthly = cur.execute(
                f"""SELECT
                    to_char(date_trunc('month', s.visit_date), 'YYYY-MM') AS month,
                    COALESCE(SUM(s.line_total), 0)::float AS revenue,
                    COUNT(DISTINCT s.visit_id) FILTER (WHERE s.line_total > 0)::int AS paid_visits,
                    0::int AS empty_visits
                FROM services_rendered s
                JOIN visits v USING (visit_id)
                WHERE {date_where} AND s.service_category = %(category)s
                GROUP BY 1 ORDER BY 1""",
                params,
            ).fetchall()
        else:
            kpi = cur.execute(
                f"""SELECT
                    COALESCE(SUM(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN v.total_visit_sum ELSE 0 END), 0)::float AS total_revenue,
                    COUNT(*)::int AS total_visits,
                    COUNT(*) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0)::int AS paid_visits,
                    COUNT(*) FILTER (WHERE v.services_count = 0)::int AS empty_visits,
                    COUNT(DISTINCT v.patient_id)::int AS unique_patients
                FROM visits v WHERE {date_where}""",
                params,
            ).fetchone()

            monthly = cur.execute(
                f"""SELECT
                    to_char(date_trunc('month', v.visit_date), 'YYYY-MM') AS month,
                    COALESCE(SUM(CASE WHEN COALESCE(v.total_visit_sum, 0) > 0 THEN v.total_visit_sum ELSE 0 END), 0)::float AS revenue,
                    COUNT(*) FILTER (WHERE COALESCE(v.total_visit_sum, 0) > 0)::int AS paid_visits,
                    COUNT(*) FILTER (WHERE v.services_count = 0)::int AS empty_visits
                FROM visits v
                WHERE {date_where}
                GROUP BY 1 ORDER BY 1""",
                params,
            ).fetchall()

        var_row = cur.execute(
            "SELECT COALESCE(SUM(value_at_risk_rub), 0)::float, MAX(updated_at), MAX(forecast_as_of) FROM patient_analytics_mart"
        ).fetchone()
        clinic_revenue = kpi[0]
        category_risk = var_row[0]
        service_count = None
        if category:
            clinic_revenue = cur.execute(
                f"""SELECT COALESCE(SUM(GREATEST(v.total_visit_sum, 0)), 0)::float
                FROM visits v WHERE {date_where}""", params,
            ).fetchone()[0]
            service_count = cur.execute(
                f"""SELECT count(*) FROM services_rendered s JOIN visits v USING (visit_id)
                WHERE {date_where} AND s.service_category = %(category)s""", params,
            ).fetchone()[0]
            category_risk = cur.execute(
                """WITH category_amounts AS (
                    SELECT patient_id, COALESCE(service_category, 'Прочее и материалы') AS category,
                           SUM(line_total) AS amount
                    FROM services_rendered WHERE line_total > 0 GROUP BY 1, 2
                ), shares AS (
                    SELECT patient_id, category,
                           amount / SUM(amount) OVER (PARTITION BY patient_id) AS share
                    FROM category_amounts
                )
                SELECT COALESCE(SUM(m.value_at_risk_rub * COALESCE(s.share, 1)), 0)::float
                FROM patient_analytics_mart m LEFT JOIN shares s USING (patient_id)
                WHERE COALESCE(s.category, 'Прочее и материалы') = %(category)s""", params,
            ).fetchone()[0]

    total_rev, total_visits, paid_visits, empty_visits, unique_patients = kpi
    return {
        "total_revenue": round(total_rev, 2),
        "total_visits": total_visits,
        "paid_visits": paid_visits,
        "empty_visits": empty_visits,
        "empty_visits_pct": round(100.0 * empty_visits / total_visits, 2) if total_visits else 0.0,
        "avg_paid_check": round(total_rev / paid_visits, 2) if paid_visits else None,
        "unique_patients": unique_patients,
        "value_at_risk_rub": round(category_risk, 2),
        "risk_share_pct": round(100 * category_risk / var_row[0], 1) if var_row[0] else 0,
        "revenue_share_pct": round(100 * total_rev / clinic_revenue, 1) if clinic_revenue else 0,
        "service_count": service_count,
        "mart_updated_at": var_row[1],
        "forecast_as_of": var_row[2],
        "data_source": mode,
        "has_mixed_demo_rows": mixed,
        "monthly_series": [
            {"month": m, "revenue": round(r, 2), "paid_visits": pv, "empty_visits": ev}
            for m, r, pv, ev in monthly
        ],
    }


@router.get("/portfolio")
def dashboard_portfolio(
    category: str | None = None,
    date_from: date | None = Query(default=None, alias="from"),
    date_to: date | None = Query(default=None, alias="to"),
):
    with connect() as db, db.cursor() as cur:
        _, mixed, scoped = apply_active_data_scope(cur)
        params = {"category": category, "date_from": date_from, "date_to": date_to}
        date_where = """(%(date_from)s::date IS NULL OR v.visit_date >= %(date_from)s)
                   AND (%(date_to)s::date IS NULL OR v.visit_date <= %(date_to)s)"""
        actual_cats = cur.execute(
            f"""SELECT s.service_category, COUNT(*)::int AS lines, COALESCE(SUM(s.line_total), 0)::float AS amount
            FROM services_rendered s JOIN visits v USING (visit_id)
            WHERE {date_where} GROUP BY 1 ORDER BY 3 DESC""",
            params,
        ).fetchall()
        present = {r[0] for r in actual_cats}
        cats = actual_cats + [(c, 0, 0.0) for c in CATEGORIES if c not in present]
        total_amt = sum(r[2] for r in cats) or 1.0

        subcats = cur.execute(
            f"""SELECT service_category, stage, COUNT(*)::int AS lines,
                      COALESCE(SUM(line_total), 0)::float AS amount,
                      COUNT(DISTINCT patient_id)::int AS patients, AVG(line_total)::float
            FROM (
                SELECT s.*, CASE WHEN COALESCE(service_subcategory, '') IN ('', 'Базовое')
                               OR service_subcategory LIKE '%% / Базовое'
                               THEN 'Сопутствующие манипуляции'
                               ELSE COALESCE(NULLIF(split_part(service_subcategory, ' / ', 2), ''), service_subcategory)
                          END AS stage
                FROM services_rendered s JOIN visits v USING (visit_id)
                WHERE {date_where} AND (%(category)s::text IS NULL OR service_category = %(category)s)
            ) s GROUP BY 1, 2 ORDER BY 1, (stage = 'Сопутствующие манипуляции'), 4 DESC""",
            params,
        ).fetchall()

        empty_reasons = cur.execute(
            f"""SELECT COALESCE(empty_reason_code, 'UNKNOWN_EMPTY') AS code, COUNT(*)::int AS cards
            FROM visits v WHERE services_count = 0 AND {date_where} GROUP BY 1 ORDER BY 2 DESC""",
            params,
        ).fetchall()

        segments = cur.execute(
            """SELECT COALESCE(business_segment, 'Без сегмента') AS segment,
                COUNT(*)::int AS patients,
                COALESCE(SUM(ltv_actual), 0)::float AS revenue,
                COALESCE(SUM(value_at_risk_rub), 0)::float AS value_at_risk,
                COALESCE(SUM(ltv_conditional), 0)::float AS annual_revenue
            FROM patient_analytics_mart GROUP BY 1 ORDER BY 3 DESC"""
        ).fetchall()

        doctors = cur.execute(
            f"""SELECT d.doctor_code,
                COUNT(*)::int AS lines,
                COALESCE(SUM(s.line_total), 0)::float AS amount,
                COUNT(DISTINCT s.patient_id)::int AS patients
            FROM services_rendered s
            JOIN doctors d ON d.doctor_name = s.doctor_name
            JOIN visits v USING (visit_id)
            WHERE {date_where} AND (%(category)s::text IS NULL OR s.service_category = %(category)s)
            GROUP BY 1 ORDER BY 3 DESC, 1 LIMIT 6""",
            params,
        ).fetchall()

        rules_table = "service_associations a"
        rules_params = None
        if scoped:
            rules, _, _ = transition_rules(cur)
            rules_table = """json_to_recordset(%s) AS a(
                antecedent text, consequent text, pair_patients int,
                support numeric, confidence numeric, lift numeric)"""
            rules_params = (Json(rules),)
        associations = cur.execute(
            f"""WITH last_seen AS (
                SELECT patient_id, service_category, MAX(visit_date) AS last_day
                FROM services_rendered GROUP BY 1, 2
            ), checks AS (
                SELECT service_category, visit_id, SUM(line_total) AS amount
                FROM services_rendered GROUP BY 1, 2 HAVING SUM(line_total) > 0
            ), average_checks AS (
                SELECT service_category, AVG(amount) AS amount FROM checks GROUP BY 1
            )
            SELECT a.antecedent, a.consequent, a.pair_patients, a.support::float,
                   a.confidence::float, a.lift::float, (eligible.n * a.confidence * c.amount)::float,
                   eligible.n, c.amount::float
            FROM {rules_table} LEFT JOIN average_checks c ON c.service_category = a.consequent
            CROSS JOIN LATERAL (
                SELECT COUNT(*) AS n FROM last_seen s
                WHERE s.service_category = a.antecedent
                  AND s.last_day >= (SELECT MAX(visit_date) FROM visits) - 180
                  AND NOT EXISTS (SELECT 1 FROM last_seen other WHERE other.patient_id = s.patient_id
                                  AND other.service_category = a.consequent)
            ) eligible ORDER BY a.lift DESC, a.confidence DESC LIMIT 12""",
            rules_params,
        ).fetchall()

        model = current_metrics(cur)

    return {
        "categories": [
            {"category": c, "lines": n, "amount": round(a, 2), "pct": round(100.0 * a / total_amt, 2)}
            for c, n, a in cats
        ],
        "subcategories": [
            {"category": c, "subcategory": sc, "lines": n, "amount": round(a, 2),
             "patients": p, "avg_line": round(avg or 0, 2)}
            for c, sc, n, a, p, avg in subcats
        ],
        "empty_reasons": [{"code": code, "cards": cnt} for code, cnt in empty_reasons],
        "segments_rfm": [
            {"segment": seg, "patients": cnt, "revenue": round(rev, 2),
             "value_at_risk": round(var, 2), "annual_revenue": round(annual, 2)}
            for seg, cnt, rev, var, annual in segments
        ],
        "doctors_top": [
            {"doctor_code": dc, "lines": n, "amount": round(a, 2), "patients": p}
            for dc, n, a, p in doctors
        ],
        "top_associations": [
            {
                "antecedent": a, "consequent": c, "pair_patients": pp,
                "support": round(s, 4), "confidence": round(conf, 4), "lift": round(lf, 3),
                "potential_rub": round(potential, 2) if potential is not None else None,
                "eligible_patients": eligible,
                "target_avg_check": round(check, 2) if check is not None else None,
            }
            for a, c, pp, s, conf, lf, potential, eligible, check in associations
        ],
        "ml_metrics": model["metrics"],
        "is_demo_mode": model["is_demo_mode"],
        "data_source": model["data_source"],
        "has_mixed_demo_rows": mixed,
    }


@router.get("/executive")
def executive_overview(month: str | None = Query(default=None, pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")):
    with connect() as db, db.cursor() as cur:
        mode, mixed, _ = apply_active_data_scope(cur)
        return {**report(cur, month), "data_source": mode, "has_mixed_demo_rows": mixed}
