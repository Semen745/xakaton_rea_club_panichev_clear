"""Seven clinical care triggers aligned with docs/triggers.md (strict priority order)."""
from collections import defaultdict
from datetime import date
import os

from ..etl.classify import DIAG, ENDO, HYG, IMPL, KIDS, ORTH, PERIO, PROS, THER

IMPLANT_FOLLOWUP_MIN_DAYS = 90
DIAG_FOLLOWUP_MAX_DAYS = 90

# Urgency score (0..1) used in hybrid priority_score (35% weight)
TRIGGER_URGENCY = {
    "IMPLANT_NO_CROWN": 1.00,
    "ORTHO_CONTROL": 0.90,
    "ENDO_FOLLOWUP": 0.85,
    "DIAG_NO_TREATMENT": 0.72,
    "HYGIENE_OVERDUE": 0.65,
    "PERIO_SUPPORT": 0.68,
    "KIDS_CHECKUP": 0.62,
}

UNFINISHED_TRIGGERS = {"IMPLANT_NO_CROWN", "ORTHO_CONTROL", "ENDO_FOLLOWUP", "DIAG_NO_TREATMENT"}


def evaluate_patient_trigger(
    as_of: date,
    gender: str,
    services: list[tuple[date, str, str]],
    ortho_threshold_days: int = 60,
) -> dict:
    """Pure deterministic evaluation of the 7 clinical triggers for one patient.

    services: list of (visit_date, service_category, service_subcategory) sorted ascending by date.
    """
    if not services:
        return {
            "trigger_code": None,
            "trigger_reason": None,
            "unfinished_treatment_flag": False,
            "next_best_service": "Первичная диагностика и осмотр",
            "recommended_tone": "care_neutral" if gender == "U" else "care_warm",
        }

    has_kids = any(
        cat == KIDS or sub == f"{ORTH} / Детская аппаратура"
        for _, cat, sub in services
    )
    if gender == "U":
        tone = "care_neutral_parent" if has_kids else "care_neutral"
    else:
        tone = "care_parent" if has_kids else "care_warm"

    # 1. Implant placement stays eligible until permanent prosthetics are recorded.
    implant_dates = [d for d, cat, sub in services if sub == f"{IMPL} / Установка импланта"]
    perm_crown_dates = [d for d, cat, sub in services if sub == f"{PROS} / Постоянная конструкция"]
    if implant_dates:
        last_impl = max(implant_dates)
        has_later_crown = any(d >= last_impl for d in perm_crown_dates)
        gap = (as_of - last_impl).days
        if not has_later_crown and gap >= IMPLANT_FOLLOWUP_MIN_DAYS:
            return {
                "trigger_code": "IMPLANT_NO_CROWN",
                "trigger_reason": f"Установка импланта {gap} дн. назад без последующего постоянного протезирования",
                "unfinished_treatment_flag": True,
                "next_best_service": "Контроль остеоинтеграции и планирование коронки",
                "recommended_tone": tone,
            }

    # 2. ORTHO_CONTROL: Active orthodontics without control/activation >60-90 days
    active_ortho_stages = {f"{ORTH} / Старт лечения", f"{ORTH} / Активация и контроль", f"{ORTH} / Детская аппаратура"}
    ortho_active_dates = [d for d, cat, sub in services if sub in active_ortho_stages]
    ortho_end_dates = [d for d, cat, sub in services if sub == f"{ORTH} / Снятие и ретенция"]
    if ortho_active_dates:
        last_active = max(ortho_active_dates)
        finished = any(d >= last_active for d in ortho_end_dates)
        gap = (as_of - last_active).days
        if not finished and gap >= ortho_threshold_days:
            return {
                "trigger_code": "ORTHO_CONTROL",
                "trigger_reason": f"Активный этап ортодонтии без плановой активации {gap} дн.",
                "unfinished_treatment_flag": True,
                "next_best_service": "Плановый контрольный осмотр и активация у ортодонта",
                "recommended_tone": tone,
            }

    # 3. Final restoration may be recorded on the same day as the endodontic work.
    endo_dates = [d for d, cat, sub in services if cat == ENDO]
    completed_stages = {f"{PROS} / Постоянная конструкция", f"{THER} / Восстановление зуба"}
    if endo_dates:
        last_endo = max(endo_dates)
        has_restore = any(d >= last_endo and sub in completed_stages for d, _, sub in services)
        gap = (as_of - last_endo).days
        if not has_restore and gap > 45:
            return {
                "trigger_code": "ENDO_FOLLOWUP",
                "trigger_reason": f"Эндодонтическое лечение {gap} дн. назад без финального восстановления зуба",
                "unfinished_treatment_flag": True,
                "next_best_service": "Осмотр после лечения каналов и планирование реставрации/коронки",
                "recommended_tone": tone,
            }

    # 4. DIAG_NO_TREATMENT: Diagnostics/consultation >21 days without subsequent treatment
    diag_dates = [d for d, cat, sub in services if cat == DIAG]
    treat_dates = [d for d, cat, sub in services if cat not in (DIAG, "Прочее и материалы", "Анестезия и седация")]
    if diag_dates:
        last_diag = max(diag_dates)
        has_treat_after = any(d >= last_diag for d in treat_dates)
        gap = (as_of - last_diag).days
        if not has_treat_after and 21 < gap <= DIAG_FOLLOWUP_MAX_DAYS:
            return {
                "trigger_code": "DIAG_NO_TREATMENT",
                "trigger_reason": f"Пройдена диагностика {gap} дн. назад без перехода к плану лечения",
                "unfinished_treatment_flag": True,
                "next_best_service": "Обсуждение плана лечения и удобного графика визитов",
                "recommended_tone": tone,
            }

    # 5. HYGIENE_OVERDUE: >180 days since last professional hygiene
    hyg_dates = [d for d, cat, sub in services if cat == HYG]
    if hyg_dates:
        gap = (as_of - max(hyg_dates)).days
        if gap > 180:
            return {
                "trigger_code": "HYGIENE_OVERDUE",
                "trigger_reason": f"Прошло {gap} дн. после предыдущей профессиональной гигиены (>180 дн.)",
                "unfinished_treatment_flag": False,
                "next_best_service": "Плановая профессиональная гигиена полости рта",
                "recommended_tone": tone,
            }

    # 6. PERIO_SUPPORT: Periodontics >120 days without follow-up
    perio_dates = [d for d, cat, sub in services if cat == PERIO]
    if perio_dates:
        gap = (as_of - max(perio_dates)).days
        if gap > 120:
            return {
                "trigger_code": "PERIO_SUPPORT",
                "trigger_reason": f"Пародонтологическое лечение {gap} дн. назад без поддерживающего контроля (>120 дн.)",
                "unfinished_treatment_flag": False,
                "next_best_service": "Поддерживающий пародонтологический осмотр",
                "recommended_tone": tone,
            }

    # 7. KIDS_CHECKUP: Pediatric dentistry or pediatric ortho >150 days without checkup
    kids_dates = [
        d for d, cat, sub in services
        if cat == KIDS or sub == f"{ORTH} / Детская аппаратура"
    ]
    if kids_dates:
        gap = (as_of - max(kids_dates)).days
        if gap > 150:
            return {
                "trigger_code": "KIDS_CHECKUP",
                "trigger_reason": f"Детский приём/аппаратура {gap} дн. назад без профилактического осмотра (>150 дн.)",
                "unfinished_treatment_flag": False,
                "next_best_service": "Профилактический детский осмотр и контроль прикуса",
                "recommended_tone": tone,
            }

    return {
        "trigger_code": None,
        "trigger_reason": None,
        "unfinished_treatment_flag": False,
        "next_best_service": None,
        "recommended_tone": tone,
    }


def apply_triggers(cur) -> dict:
    """Evaluate all 7 triggers for every patient and update ilfa.patient_analytics_mart."""
    as_of = cur.execute("SELECT COALESCE(MAX(visit_date), CURRENT_DATE) FROM visits").fetchone()[0]
    ortho_days = int(os.getenv("ORTHO_CONTROL_DAYS", "60"))

    genders = dict(cur.execute("SELECT patient_id, gender FROM patients").fetchall())
    by_patient = defaultdict(list)
    for pid, dt, cat, sub in cur.execute(
        "SELECT patient_id, visit_date, service_category, service_subcategory "
        "FROM services_rendered ORDER BY patient_id, visit_date, row_id"
    ):
        by_patient[pid].append((dt, cat, sub))

    updates = []
    triggered_count = 0
    unfinished_count = 0
    for pid, gender in genders.items():
        res = evaluate_patient_trigger(as_of, gender, by_patient.get(pid, []), ortho_threshold_days=ortho_days)
        if res["trigger_code"]:
            triggered_count += 1
        if res["unfinished_treatment_flag"]:
            unfinished_count += 1
        updates.append((
            res["unfinished_treatment_flag"],
            res["trigger_code"],
            res["trigger_reason"],
            res["next_best_service"],
            res["recommended_tone"],
            res["unfinished_treatment_flag"],
            pid,
        ))

    cur.executemany(
        """UPDATE patient_analytics_mart
        SET unfinished_treatment_flag = %s,
            trigger_code = %s,
            trigger_reason = %s,
            next_best_service = %s,
            recommended_tone = %s,
            business_segment = CASE
                WHEN %s THEN 'Незавершённое лечение'
                WHEN business_segment = 'Незавершённое лечение' OR business_segment IS NULL
                    THEN ilfa.rfm_business_segment(
                        substring(rfm_code FROM '^R([1-5])F[1-5]M[1-5]$')::int,
                        substring(rfm_code FROM '^R[1-5]F[1-5]M([1-5])$')::int,
                        paid_visits,
                        recency_days)
                ELSE business_segment
            END,
            updated_at = now()
        WHERE patient_id = %s""",
        updates,
    )
    return {"patients": len(updates), "triggered": triggered_count, "unfinished": unfinished_count}
