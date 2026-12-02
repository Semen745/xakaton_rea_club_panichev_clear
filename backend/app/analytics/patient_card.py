"""Explain a visit forecast and suggest an intake option with a historical price."""
from ..etl.classify import CLINICAL_CATEGORIES, DIAG, HYG, KIDS, ORTH, PERIO, PROS

ORTHO_CONTROL_STAGE = f"{ORTH} / Активация и контроль"
CONSULTATION_NAMES = r"осмотр|консультац|контроль"
DEMO_CONSULTATION_RUB = 1500

# A price is estimated only from rows matching this category, stage and name pattern.
VISIT_OPTIONS = {
    "IMPLANT_NO_CROWN": ("Контрольный осмотр после имплантации", DIAG, None, CONSULTATION_NAMES),
    "ORTHO_CONTROL": ("Плановый контроль у ортодонта", ORTH, ORTHO_CONTROL_STAGE, None),
    "ENDO_FOLLOWUP": ("Контрольный осмотр после лечения каналов", DIAG, None, CONSULTATION_NAMES),
    "DIAG_NO_TREATMENT": ("Консультация по плану лечения", DIAG, None, CONSULTATION_NAMES),
    "HYGIENE_OVERDUE": ("Профессиональная гигиена", HYG, None, r"гигиен|air[- ]?flow|снятие зубных отложений|скайлинг"),
    "PERIO_SUPPORT": ("Поддерживающий осмотр у пародонтолога", PERIO, None, CONSULTATION_NAMES),
    "KIDS_CHECKUP": ("Профилактический детский осмотр", KIDS, None, CONSULTATION_NAMES),
}
PLAN_REVIEW = ("Плановый осмотр и уточнение плана", DIAG, None, CONSULTATION_NAMES)
PROSTHETIC_STAGE = ("Обсудить постоянную конструкцию с врачом", PROS, f"{PROS} / Постоянная конструкция", None)
NEUTRAL_FACTORS = {
    "recency_to_interval_ratio": "отношение паузы к привычному интервалу",
    "peer_interval_ratio": "отношение паузы к типичному интервалу по направлению",
    "visits_trend_90_vs_prev90": "изменение частоты визитов",
    "empty_visit_ratio": "доля записей без услуг",
    "last_visit_was_empty": "тип последней записи",
    "active_ortho_flag": "этап ортодонтического лечения",
    "unfinished_implant_flag": "этап имплантации",
}


def visit_verdict(risk):
    if risk is None:
        return "Недостаточно данных"
    if risk < 0.15:
        return "Очень вероятно, что придёт"
    if risk < 0.4:
        return "Скорее придёт"
    if risk <= 0.6:
        return "Пока неясно"
    if risk < 0.9:
        return "Скорее не придёт"
    return "Крайне маловероятно, что придёт"


def explain_main_factor(factor):
    if not factor or not factor["impact"]:
        return None
    effect = "повышает" if factor["impact"] > 0 else "снижает"
    name = NEUTRAL_FACTORS.get(factor["feature"], factor["label_ru"].lower())
    return f"Главный фактор — {name}. Он {effect} оценку риска."


def visit_outlook(risk, method, as_of, last_paid, median_gap, paid_days, factors=()):
    """Summarize the 90-day forecast alongside the observed visit cadence."""
    if last_paid is None:
        explanation = "В истории пока нет платных визитов, поэтому привычный график неизвестен."
    else:
        days = (as_of - last_paid).days
        explanation = f"С последнего платного визита прошло {days} дн."
        if median_gap and paid_days >= 3:
            gap_text = f"{median_gap:g}".replace(".", ",")
            explanation += f" Обычно между визитами около {gap_text} дн."
            if days >= 2 * median_gap:
                explanation += " Пропущено как минимум два привычных интервала."
            elif days <= median_gap:
                explanation += " Текущая пауза укладывается в привычный график."
            else:
                explanation += " Пауза уже длиннее обычной."
        else:
            explanation += " Платных визитов пока мало, чтобы судить о привычном графике."

    return {
        "verdict": visit_verdict(risk),
        "explanation": explanation,
        "as_of": as_of,
        "is_baseline": method == "fallback_baseline",
        "model_explanation": explain_main_factor(next(iter(factors or ()), None)) if method == "catboost_hurdle" else None,
    }


def horizon_outlooks(profile, outlook):
    """Explain the estimate that was actually published for each time window."""
    stored_reasons = profile["horizon_shap_reasons"] or {}
    forecasts = []
    for days, risk in ((30, profile["churn_prob_30d"]), (90, profile["churn_prob"]), (180, profile["churn_prob_180d"])):
        if days == 90:
            reason = outlook["model_explanation"]
            if outlook["is_baseline"]:
                reason = "Базовая оценка по истории визитов."
        else:
            stored = stored_reasons.get(str(days), {})
            if stored.get("aligned_to_90d"):
                reason = "Этот прогноз согласован с оценкой на 90 дней."
                if outlook["model_explanation"]:
                    reason += f" {outlook['model_explanation']}"
            else:
                reason = explain_main_factor(stored.get("factor"))
        forecasts.append({"days": days, "verdict": visit_verdict(risk), "reason": reason if risk is not None else None})
    return forecasts


def history_for_patient(cur, patient_id, as_of):
    return cur.execute(
        """WITH cutoff AS (
            SELECT COALESCE(%s::date, (SELECT max(visit_date) FROM visits)) AS as_of
        ), paid_dates AS (
            SELECT DISTINCT visit_date FROM visits
            WHERE patient_id = %s AND total_visit_sum > 0 AND visit_date <= (SELECT as_of FROM cutoff)
        ), intervals AS (
            SELECT visit_date, visit_date - lag(visit_date) OVER (ORDER BY visit_date) AS gap
            FROM paid_dates
        )
        SELECT (SELECT as_of FROM cutoff), max(visit_date),
               percentile_cont(0.5) WITHIN GROUP (ORDER BY gap), count(*)
        FROM intervals""",
        (as_of, patient_id),
    ).fetchone()


def historical_price(cur, patient_id, is_demo, category, stage, name_pattern):
    personal, personal_count, group, group_count = cur.execute(
        """SELECT
            percentile_cont(0.5) WITHIN GROUP (ORDER BY s.line_total / s.qty)
                FILTER (WHERE s.patient_id = %(patient)s),
            count(*) FILTER (WHERE s.patient_id = %(patient)s),
            percentile_cont(0.5) WITHIN GROUP (ORDER BY s.line_total / s.qty),
            count(*)
        FROM services_rendered s
        JOIN visits v USING (visit_id)
        WHERE s.service_category = %(category)s
          AND (%(stage)s::text IS NULL OR s.service_subcategory = %(stage)s)
          AND (%(pattern)s::text IS NULL OR s.raw_service_name ~* %(pattern)s)
          AND (v.source_filename LIKE 'demo-visit-%%') = %(demo)s
          AND s.line_total > 0 AND s.qty > 0 AND v.total_visit_sum > 0""",
        {"patient": patient_id, "category": category, "stage": stage, "pattern": name_pattern, "demo": is_demo},
    ).fetchone()
    if personal_count:
        return {"rub": float(personal), "source": "patient_history", "samples": personal_count}
    if group_count:
        return {"rub": float(group), "source": "service_history", "samples": group_count}
    if is_demo and category == DIAG:
        return {"rub": DEMO_CONSULTATION_RUB, "source": "demo_tariff", "samples": 0}
    return {"rub": None, "source": "unavailable", "samples": 0}


def service_recommendations(cur, profile):
    trigger = profile["trigger_code"]
    option = VISIT_OPTIONS.get(trigger)
    reason = profile["trigger_reason"]
    if option is None:
        last_service = cur.execute(
            """SELECT s.service_category, s.service_subcategory
            FROM services_rendered s JOIN visits v USING (visit_id)
            WHERE s.patient_id = %s AND v.total_visit_sum > 0
              AND s.service_category = ANY(%s)
            ORDER BY v.visit_date DESC, v.visit_id DESC, s.line_total DESC, s.row_id
            LIMIT 1""",
            (profile["patient_id"], list(CLINICAL_CATEGORIES)),
        ).fetchone()
        option = PLAN_REVIEW
        if last_service and last_service[1] == ORTHO_CONTROL_STAGE:
            option = VISIT_OPTIONS["ORTHO_CONTROL"]
            reason = "В последнем платном визите был контроль у ортодонта. Уточнить дату следующего визита."
        elif last_service:
            reason = f"Последнее платное направление — «{last_service[0]}». Уточнить у врача, нужен ли следующий визит."
        else:
            reason = "Уточнить цель визита и согласовать подходящий тип приёма."

    options = [(option, reason)]
    if trigger == "IMPLANT_NO_CROWN":
        options.append((PROSTHETIC_STAGE, "В истории после имплантации ещё нет постоянной конструкции."))

    return [
        {
            "name": name,
            "reason": why,
            "price_group": stage or category,
            "price": historical_price(cur, profile["patient_id"], profile["is_demo"], category, stage, pattern),
        }
        for (name, category, stage, pattern), why in options
    ]
