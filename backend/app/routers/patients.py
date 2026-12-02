"""Patient queue and detail endpoints: GET /api/patients/queue and GET /api/patients/{patient_id}."""
import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from ..analytics.patient_card import (
    history_for_patient, horizon_outlooks, service_recommendations, visit_outlook, visit_verdict,
)
from ..analytics.executive import LATEST_STATUS
from ..db import connect
from ..analytics.scope import apply_active_data_scope
from ..analytics.journeys import HISTORY, Journey, journey_params
from ..etl.classify import CLINICAL_CATEGORIES, DIAG, ENDO, HYG, IMPL, KIDS, ORTH, PERIO
from ..llm.generator import render_local_name
from ..messaging.renderer import booking_url, with_booking
from ..messaging.router import is_test_telegram_patient

router = APIRouter(prefix="/api/patients", tags=["patients"])
queue_router = APIRouter(prefix="/api", tags=["patients"])
QUEUE_RISK = {30: "m.churn_prob_30d", 90: "m.churn_prob", 180: "m.churn_prob_180d"}


@queue_router.get("/queue")
@router.get("/queue")
def patients_queue(
    trigger: str | None = Query(default=None),
    segment: str | None = Query(default=None),
    min_risk: float = Query(default=0.0, ge=0.0, le=1.0),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    sort: Literal["priority", "risk_high", "risk_low"] = "priority",
    horizon: int = 90,
    sort_by: Literal["priority", "churn_prob", "last_visit"] | None = None,
    sort_dir: Literal["desc", "asc"] | None = None,
    search: str | None = Query(default=None, max_length=80),
    journey: Journey | None = None,
    drafts_only: bool = False,
    from_category: str | None = None,
    to_category: str | None = None,
):
    if horizon not in QUEUE_RISK:
        raise HTTPException(422, "Допустимые горизонты: 30, 90 и 180 дней")
    risk = QUEUE_RISK[horizon]
    mode = sort_by or ("priority" if sort == "priority" else "churn_prob")
    direction = (sort_dir or ("asc" if mode == "last_visit" or sort == "risk_low" else "desc")).upper()
    order = {
        "priority": f"m.priority_score {direction} NULLS LAST, m.value_at_risk_rub {direction} NULLS LAST",
        "churn_prob": f"{risk} {direction} NULLS LAST",
        "last_visit": f"p.last_visit_date {direction} NULLS LAST",
    }[mode]
    if (from_category or to_category) and (
        from_category not in CLINICAL_CATEGORIES or to_category not in CLINICAL_CATEGORIES or from_category == to_category
    ):
        raise HTTPException(status_code=422, detail="Invalid transition categories")
    search_text = (search or "").strip()
    search_id = search_text.removeprefix("#").removeprefix("№").strip().upper().removeprefix("P-")
    search_by_id = search_id.isascii() and search_id.isdecimal()
    latest_status = LATEST_STATUS.replace("m.patient_id", "p.patient_id")
    with connect() as db, db.cursor() as cur:
        if not search_by_id:
            apply_active_data_scope(cur)
        conds = [] if search_by_id else ["m.patient_id IS NOT NULL"]
        params = {"min_risk": min_risk, "limit": limit + 1, "offset": offset}
        if drafts_only:
            conds.append(f"{latest_status} = 'DRAFT'")
        if journey:
            params.update(journey_params(journey))
            conds.append("m.patient_id IN (SELECT patient_id FROM delayed)")
        if from_category and to_category:
            conds.append("""EXISTS (SELECT 1 FROM services_rendered s WHERE s.patient_id = m.patient_id
                              AND s.service_category = %(from_category)s
                              AND s.visit_date >= (SELECT MAX(visit_date) FROM visits) - 180)
                          AND NOT EXISTS (SELECT 1 FROM services_rendered s WHERE s.patient_id = m.patient_id
                              AND s.service_category = %(to_category)s)""")
            params.update(from_category=from_category, to_category=to_category)
        if trigger:
            conds.append("m.trigger_code = %(trigger)s")
            params["trigger"] = trigger
        if segment:
            conds.append("m.business_segment = %(segment)s")
            params["segment"] = segment
        if min_risk > 0:
            conds.append(f"{risk} >= %(min_risk)s")
        if search_by_id:
            conds.append("p.patient_id::text = %(id)s")
            params["id"] = search_id.lstrip("0") or "0"
        elif search_text:
            conds.append("strpos(lower(p.first_name), lower(%(search)s)) > 0")
            params["search"] = search_text
        where_sql = " AND ".join(conds)

        rows = cur.execute(
            (HISTORY if journey else "") + f"""SELECT
                p.patient_id,
                COALESCE(p.first_name, 'Пациент #' || p.patient_id::text) AS display_name,
                p.gender,
                m.rfm_code,
                m.business_segment,
                m.trigger_code,
                m.trigger_reason,
                m.next_best_service,
                {risk}::float, m.churn_prob::float,
                m.expected_spend_90d::float,
                m.value_at_risk_rub::float,
                m.priority_score::float,
                m.recency_days,
                m.ltv_actual::float,
                {latest_status} AS message_status, array_remove(ARRAY[CASE WHEN f.has_telegram_active THEN 'TG' END,CASE WHEN f.has_email THEN 'Mail' END,CASE WHEN f.has_phone THEN 'Tel' END],NULL) AS channels
            FROM patients p
            LEFT JOIN patient_analytics_mart m USING (patient_id)
            LEFT JOIN patient_channel_flags_v f USING (patient_id)
            WHERE {where_sql}
            ORDER BY {order}, p.patient_id
            LIMIT %(limit)s OFFSET %(offset)s""",
            params,
        ).fetchall()

        cutoff = cur.execute("SELECT MAX(visit_date) FROM visits").fetchone()[0]

    cols = (
        "patient_id", "display_name", "gender", "rfm_code", "business_segment",
        "trigger_code", "trigger_reason", "next_best_service", "churn_prob", "churn_prob_90d",
        "expected_spend_90d", "value_at_risk_rub", "priority_score",
        "recency_days", "ltv_actual", "message_status", "channels",
    )
    items = [dict(zip(cols, r)) for r in rows[:limit]]
    for item in items:
        item["visit_verdict_90d"] = visit_verdict(item.pop("churn_prob_90d"))
        item["churn_horizon_days"] = horizon
        item["segment"] = item["business_segment"]
        item["letter_status"] = item["message_status"]
    return {"items": items, "has_more": len(rows) > limit, "cutoff": cutoff}


@router.get("/{patient_id}")
def patient_detail(patient_id: int):
    with connect() as db, db.cursor() as cur:
        row = cur.execute(
            """SELECT
                p.patient_id, p.first_name, p.gender, p.first_visit_date, p.last_visit_date,
                m.total_visits, m.paid_visits, m.empty_visits, m.ltv_actual::float, m.ltv_conditional::float,
                m.avg_check::float, m.recency_days, m.rfm_code, m.business_segment,
                m.unfinished_treatment_flag, m.trigger_code, m.trigger_reason,
                m.next_best_service, m.recommended_tone, m.churn_prob::float,
                m.expected_spend_90d::float, m.value_at_risk_rub::float,
                m.top_shap_reasons, m.priority_score::float,
                m.churn_prob_30d::float, m.churn_prob_180d::float, m.churn_90d_method,
                m.forecast_as_of, demo.patient_id IS NOT NULL, m.horizon_shap_reasons, p.identity_source
            FROM patients p
            LEFT JOIN patient_analytics_mart m USING (patient_id)
            LEFT JOIN demo_patients demo USING (patient_id)
            WHERE p.patient_id = %s""",
            (patient_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Patient not found")
        keys = (
            "patient_id", "first_name", "gender", "first_visit_date", "last_visit_date",
            "total_visits", "paid_visits", "empty_visits", "ltv_actual", "ltv_conditional",
            "avg_check", "recency_days", "rfm_code", "business_segment",
            "unfinished_treatment_flag", "trigger_code", "trigger_reason",
            "next_best_service", "recommended_tone", "churn_prob",
            "expected_spend_90d", "value_at_risk_rub", "top_shap_reasons", "priority_score",
            "churn_prob_30d", "churn_prob_180d", "churn_90d_method", "forecast_as_of", "is_demo", "horizon_shap_reasons",
        )
        profile = dict(zip(keys, row))
        profile["test_telegram_available"] = is_test_telegram_patient(patient_id, row[-1])
        profile["visit_outlook"] = visit_outlook(
            profile["churn_prob"], profile["churn_90d_method"],
            *history_for_patient(cur, patient_id, profile["forecast_as_of"]),
            factors=profile["top_shap_reasons"],
        )
        profile["visit_outlook"]["horizons"] = horizon_outlooks(profile, profile["visit_outlook"])
        profile.pop("horizon_shap_reasons")
        profile["service_recommendations"] = service_recommendations(cur, profile)

        visits = cur.execute(
            """SELECT v.visit_id, v.visit_date, v.total_visit_sum::float, v.services_count, v.empty_reason_code,
                COALESCE(
                    (SELECT json_agg(json_build_object(
                        'category', s.service_category,
                        'subcategory', s.service_subcategory,
                        'doctor_code', COALESCE(d.doctor_code, 'D000'),
                        'amount', s.line_total
                    ) ORDER BY s.source_row)
                    FROM services_rendered s
                    LEFT JOIN doctors d ON d.doctor_name = s.doctor_name
                    WHERE s.visit_id = v.visit_id),
                    '[]'::json
                ) AS services
            FROM visits v
            WHERE v.patient_id = %s
            ORDER BY v.visit_date DESC, v.visit_id DESC
            LIMIT 30""",
            (patient_id,),
        ).fetchall()

        link = booking_url(cur)
        draft = cur.execute(
            """SELECT msg_id, trigger_code, tone_style, generated_text_masked, final_text, llm_provider, status, updated_at, llm_reason
            FROM communications_cache
            WHERE patient_id = %s
            ORDER BY updated_at DESC, msg_id DESC LIMIT 1""",
            (patient_id,),
        ).fetchone()

        cutoff = cur.execute("SELECT MAX(visit_date) FROM visits").fetchone()[0]
        rules = {
            "IMPLANT_NO_CROWN": (90, [], [f"{IMPL} / Установка импланта"]),
            "ORTHO_CONTROL": (int(os.getenv("ORTHO_CONTROL_DAYS", "60")), [],
                              [f"{ORTH} / {stage}" for stage in ("Старт лечения", "Активация и контроль", "Детская аппаратура")]),
            "ENDO_FOLLOWUP": (45, [ENDO], []),
            "DIAG_NO_TREATMENT": (21, [DIAG], []),
            "HYGIENE_OVERDUE": (180, [HYG], []),
            "PERIO_SUPPORT": (120, [PERIO], []),
            "KIDS_CHECKUP": (150, [KIDS], [f"{ORTH} / Детская аппаратура"]),
        }
        timeline = None
        if cutoff and profile["trigger_code"] in rules:
            norm, categories, stages = rules[profile["trigger_code"]]
            anchor = cur.execute(
                """SELECT MAX(visit_date) FROM services_rendered WHERE patient_id = %s
                   AND (service_category = ANY(%s) OR service_subcategory = ANY(%s))""",
                (patient_id, categories, stages),
            ).fetchone()[0]
            if anchor:
                timeline = {"since": anchor, "norm_days": norm, "elapsed_days": (cutoff - anchor).days}

    profile["booking_url"] = link
    profile["report_cutoff"] = cutoff
    profile["care_timeline"] = timeline
    profile["next_action"] = profile["next_best_service"] or "Проверить план лечения"
    profile["visit_history"] = [
        {
            "visit_id": v[0], "visit_date": v[1], "total_visit_sum": v[2],
            "services_count": v[3], "empty_reason_code": v[4], "services": v[5],
        }
        for v in visits
    ]
    if draft:
        profile["draft"] = {
            "message_id": draft[0],
            "trigger_code": draft[1],
            "tone_style": draft[2],
            "body_text": with_booking(draft[4] or render_local_name(draft[3], profile["first_name"]), link, truncate=True),
            "llm_provider": draft[5],
            "llm_reason": draft[8],
            "status": draft[6],
            "updated_at": draft[7],
        }
    else:
        profile["draft"] = None
    return profile
