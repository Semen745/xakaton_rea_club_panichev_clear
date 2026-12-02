"""Dashboard routes and queue membership use the same dated service history."""
import os
from typing import Literal

from ..etl.classify import IMPL, ORTH, PROS
from .triggers import IMPLANT_FOLLOWUP_MIN_DAYS

Journey = Literal["prosthetics", "implants", "orthodontics"]

ROUTES = {
    "prosthetics": (PROS, ["Слепки и моделирование", "Временные конструкции", "Постоянные конструкции"]),
    "implants": (IMPL, ["Диагностика и планирование", "Установка и костная пластика", "Постоянное протезирование"]),
    "orthodontics": (ORTH, ["Старт лечения", "Активация и контроль", "Снятие и ретенция"]),
}

# A subsequent permanent prosthetic service is the existing implant trigger's proxy
# for restoration. The data has no tooth identifier to establish a clinical link.
HISTORY = """
WITH cutoff AS (SELECT MAX(visit_date) AS day FROM visits),
source AS (
    SELECT patient_id, visit_date, visit_id, line_total, service_category AS category,
           COALESCE(NULLIF(split_part(service_subcategory, ' / ', 2), ''), service_subcategory) AS stage,
           raw_service_name AS name
    FROM services_rendered
), placements AS (
    SELECT patient_id, MIN(visit_date) AS first_implant FROM source
    WHERE category = 'Имплантация и костная пластика' AND stage = 'Установка импланта'
    GROUP BY patient_id
), events AS (
    SELECT s.*, CASE
        WHEN %(journey)s = 'prosthetics' THEN CASE stage
            WHEN 'Моделирование и слепки' THEN 1 WHEN 'Временная конструкция' THEN 2
            WHEN 'Постоянная конструкция' THEN 3 ELSE 0 END
        WHEN %(journey)s = 'orthodontics' THEN CASE
            WHEN stage IN ('Старт лечения','Детская аппаратура') THEN 1
            WHEN stage = 'Активация и контроль' THEN 2 WHEN stage = 'Снятие и ретенция' THEN 3 ELSE 0 END
        ELSE CASE
            WHEN category = 'Ортопедия' THEN 3
            WHEN stage IN ('Костная пластика','Установка импланта') THEN 2
            WHEN name ~* '(диагност|планиров)' THEN 1 ELSE 0 END
        END AS step
    FROM source s LEFT JOIN placements p USING (patient_id)
    WHERE category = %(route_category)s
       OR (%(journey)s = 'implants' AND (
           (category = 'Ортопедия' AND stage = 'Постоянная конструкция' AND visit_date >= p.first_implant)
           OR (category = 'Диагностика и консультации' AND name ~* 'имплант')))
), dates AS (
    SELECT patient_id, MAX(visit_date) FILTER (WHERE
        CASE %(journey)s WHEN 'orthodontics' THEN step IN (1,2)
        WHEN 'implants' THEN stage = 'Установка импланта' ELSE step = 2 END) AS active,
        MAX(visit_date) FILTER (WHERE step = 3) AS final
    FROM events GROUP BY patient_id
), delayed AS (
    SELECT patient_id FROM dates CROSS JOIN cutoff
    WHERE active IS NOT NULL AND (final IS NULL OR final < active)
      AND day - active >= %(min_days)s
)
"""


def journey_params(journey: Journey) -> dict:
    min_days = {"orthodontics": int(os.getenv("ORTHO_CONTROL_DAYS", "60")), "implants": IMPLANT_FOLLOWUP_MIN_DAYS, "prosthetics": 46}
    return {"journey": journey, "route_category": ROUTES[journey][0],
            "min_days": min_days[journey]}


def journey_overview(cur, journey: Journey):
    params = journey_params(journey)
    rows = cur.execute(HISTORY + """
        SELECT step, COUNT(DISTINCT patient_id), COUNT(*), SUM(line_total)::float, AVG(line_total)::float
        FROM events GROUP BY step""", params).fetchall()
    by_step = {step: dict(patients=n, lines=count, amount=amount or 0, avg_line=avg)
               for step, n, count, amount, avg in rows}
    day, count, unit = cur.execute(HISTORY + """
        , checks AS (
            SELECT patient_id, visit_id, visit_date, SUM(line_total) AS amount FROM events
            WHERE step = CASE WHEN %(journey)s = 'orthodontics' THEN 2 ELSE 3 END
            GROUP BY patient_id, visit_id, visit_date HAVING SUM(line_total) > 0
        ), quarters AS (
            SELECT SUM(amount) AS amount FROM checks GROUP BY patient_id, date_trunc('quarter', visit_date)
        )
        SELECT day, (SELECT COUNT(*) FROM delayed), CASE %(journey)s
            WHEN 'prosthetics' THEN (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM checks)
            WHEN 'implants' THEN (SELECT AVG(amount) FROM checks)
            ELSE (SELECT AVG(amount) FROM quarters) END FROM cutoff""", params).fetchone()
    empty = dict(patients=0, lines=0, amount=0, avg_line=None)
    return {"cutoff": day, "count": count, "min_days": params["min_days"], "max_days": None,
            "unit_value": round(float(unit), 2) if unit is not None else None,
            "potential": round(count * float(unit), 2) if unit is not None else (0 if not count else None),
            "steps": [dict(title=title, **by_step.get(i, empty)) for i, title in enumerate(ROUTES[journey][1], 1)],
            "support": by_step.get(0, empty)}
