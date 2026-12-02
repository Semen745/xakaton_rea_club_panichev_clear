"""One ROI audience definition shared by segment totals and campaign simulation."""
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from ..analytics.scope import apply_active_data_scope
from ..analytics.roi_calc import calculate_roi_scenario
from ..db import connect

router = APIRouter(prefix="/api/roi", tags=["roi"])
AUDIENCES = {
    "all": "TRUE", "triggers": "trigger <> ''", "no_trigger": "trigger = ''",
    "segments": "(unfinished_treatment_flag OR segment IN ('Незавершённое лечение', 'Спящие с потенциалом'))",
    "top_risk": "value_at_risk_rub > 0", "all_risk": "value_at_risk_rub > 0",
}

PROFILE = """
WITH history AS (
    SELECT patient_id, MAX(visit_date) AS last_visit,
        COUNT(*) FILTER (WHERE total_visit_sum > 0) AS paid_visits,
        COALESCE(SUM(total_visit_sum) FILTER (WHERE total_visit_sum > 0), 0) AS paid_amount
    FROM visits
    WHERE (%(date_from)s::date IS NULL OR visit_date >= %(date_from)s)
      AND (%(date_to)s::date IS NULL OR visit_date <= %(date_to)s)
    GROUP BY patient_id
), profile AS (
    SELECT COALESCE(NULLIF(trim(m.business_segment), ''), 'UNSEGMENTED') AS segment,
           COALESCE(m.trigger_code, '') AS trigger, p.patient_id, m.value_at_risk_rub,
           COALESCE(m.unfinished_treatment_flag, false) AS unfinished_treatment_flag,
           CASE WHEN %(cutoff)s::date - h.last_visit <= 90 THEN 'recent'
                WHEN %(cutoff)s::date - h.last_visit <= 180 THEN 'middle'
                ELSE 'long' END AS recency,
           h.paid_visits, h.paid_amount,
           COALESCE(h.paid_amount / NULLIF(h.paid_visits, 0), 0) AS expected_check
    FROM history h JOIN patients p USING (patient_id)
    LEFT JOIN patient_analytics_mart m USING (patient_id)
)
"""


class RoiRequest(BaseModel):
    conversion_pct: Decimal = Field(default=Decimal(12), ge=0, le=100)
    contact_cost_rub: Decimal = Field(default=Decimal(65), ge=0, le=1000000)
    avg_margin_pct: Decimal = Field(default=Decimal(42), ge=0, le=100)
    platform_monthly_cost_rub: Decimal | None = Field(default=None, ge=0, le=500000)
    platform_90d_cost_rub: Decimal | None = Field(default=None, ge=0, le=1000000000)
    trigger_filter: str | None = None
    audience: Literal["all", "triggers", "no_trigger", "segments", "top_risk", "all_risk"] = "triggers"
    segment: str | None = None
    recency: Literal["recent", "middle", "long"] | None = None
    paid_only: bool = False
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def check_budget(self):
        if self.platform_monthly_cost_rub is not None and self.platform_90d_cost_rub is not None:
            raise ValueError("Укажите бюджет только за один период")
        return self


def coverage(cur, date_from, date_to):
    if (date_from is None) != (date_to is None):
        raise HTTPException(422, "ROI_PERIOD_REQUIRES_BOTH_DATES")
    if date_from is not None and date_from > date_to:
        raise HTTPException(422, "ROI_PERIOD_REVERSED")
    snapshot = cur.execute("""SELECT MAX(visit_date), (SELECT MAX(updated_at) FROM patient_analytics_mart)
        FROM visits""").fetchone()
    return snapshot, {"cutoff": date_to or snapshot[0], "date_from": date_from, "date_to": date_to}


@router.post("/simulate")
def simulate_roi(req: RoiRequest):
    with connect() as db, db.cursor() as cur:
        mode, mixed, _ = apply_active_data_scope(cur)
        _, dates = coverage(cur, req.date_from, req.date_to)
        condition = "trigger = %(trigger_filter)s" if req.trigger_filter else AUDIENCES[req.audience]
        restriction = "ORDER BY value_at_risk_rub DESC NULLS LAST, patient_id LIMIT 500" if (
            req.audience == "top_risk" and not req.trigger_filter
        ) else ""
        row = cur.execute(PROFILE + f""", baseline AS (
            SELECT * FROM profile WHERE {condition}
              AND (NOT %(paid_only)s OR paid_visits > 0)
              AND (%(recency)s::text IS NULL OR recency = %(recency)s)
            {restriction}
        ), selected AS (
            SELECT * FROM baseline WHERE (%(segment)s::text IS NULL OR segment = %(segment)s)
        )
        SELECT (SELECT COUNT(*) FROM baseline), COUNT(*), COALESCE(SUM(expected_check), 0)
        FROM selected""", {**req.model_dump(), **dates}).fetchone()

    total, selected, checks = row
    scenarios = {
        label: calculate_roi_scenario(
            selected, 0, conversion, req.contact_cost_rub, req.avg_margin_pct,
            req.platform_monthly_cost_rub if req.platform_monthly_cost_rub is not None else 25000,
            campaign_cost_fixed=req.platform_90d_cost_rub, audience_size=total, expected_checks=checks,
        )
        for label, conversion in (
            ("conservative", max(0, req.conversion_pct - 5)), ("base", req.conversion_pct),
            ("optimistic", min(100, req.conversion_pct + 5)),
        )
    }
    return {**scenarios["base"], "assumptions": req.model_dump(mode="json"), "scenarios": scenarios,
            "data_source": mode, "has_mixed_demo_rows": mixed}


@router.get("/cohorts")
def roi_cohorts(date_from: date | None = None, date_to: date | None = None):
    with connect() as db, db.cursor() as cur:
        mode, mixed, _ = apply_active_data_scope(cur)
        snapshot, dates = coverage(cur, date_from, date_to)
        rows = cur.execute(PROFILE + f""", ranked AS (
            SELECT *,
                {AUDIENCES["segments"]} AS clinical_segment,
                COALESCE(value_at_risk_rub > 0 AND ROW_NUMBER() OVER (risk_order) <= 500, false) AS top_risk,
                COALESCE(value_at_risk_rub > 0 AND paid_visits > 0 AND
                    COUNT(*) FILTER (WHERE paid_visits > 0) OVER (risk_order) <= 500, false) AS top_risk_paying
            FROM profile
            WINDOW risk_order AS (ORDER BY value_at_risk_rub DESC NULLS LAST, patient_id)
        )
            SELECT segment, trigger, recency, clinical_segment, top_risk, top_risk_paying,
                COUNT(*), COUNT(*) FILTER (WHERE paid_visits > 0),
                SUM(paid_visits)::int, SUM(paid_amount)::float, SUM(expected_check)::float
            FROM ranked GROUP BY 1,2,3,4,5,6 ORDER BY 1,2,3,4,5,6
        """, dates).fetchall()
    keys = ("segment", "trigger", "recency", "clinical_segment", "top_risk", "top_risk_paying",
            "patients", "paying", "visits", "amount", "expected_checks")
    return {"as_of": snapshot[0], "updated": snapshot[1], "demo": mode == "demo",
            "data_source": mode, "has_mixed_demo_rows": mixed,
            "period": {"date_from": date_from, "date_to": date_to} if date_from else None,
            "rows": [dict(zip(keys, row)) for row in rows]}
