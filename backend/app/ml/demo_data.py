"""Generate fictional visit histories for training in a private PostgreSQL session."""
from datetime import date, timedelta
from random import Random

from ..db import copy_rows
from ..etl.classify import HYG, IMPL, ORTH, PROS, THER


def load_demo(cur, seed: int = 42, patient_count: int = 600) -> dict:
    rng = Random(seed)
    start = date(2025, 1, 1)
    end = date(2026, 9, 28)
    profiles = [
        (ORTH, "Активация и контроль", 36, 6400),
        (THER, "Базовое", 76, 8500),
        (HYG, "Базовое", 155, 4400),
        (PROS, "Постоянная конструкция", 53, 21800),
        (IMPL, "Установка импланта", 118, 31500),
    ]
    visits, services = [], []
    for patient_id in range(1, patient_count + 1):
        profile_index = rng.randrange(len(profiles))
        category, stage, interval, price = profiles[profile_index]
        when = start + timedelta(days=rng.randrange(550))
        cadence = interval * rng.uniform(0.65, 1.4)
        miss_rate = rng.uniform(0.05, 0.35)
        stop_rate = rng.uniform(0.04, 0.23)
        budget = rng.uniform(0.65, 1.55)
        doctor = f"D{profile_index * 3 + rng.randint(1, 3):03d}"
        while when <= end:
            visit_id = len(visits) + 1
            missed = rng.random() < miss_rate
            if missed:
                reason = rng.choice(("NO_SHOW", "CANCELLED_OR_RESCHEDULED"))
                visits.append((visit_id, patient_id, when, 0, 0, reason))
            else:
                amount = round(price * budget * rng.uniform(0.65, 1.35))
                visits.append((visit_id, patient_id, when, amount, 1, None))
                services.append((patient_id, when, category, f"{category} / {stage}", doctor, amount))
            if rng.random() < stop_rate:
                break
            days = rng.randint(5, 25) if missed else max(4, round(rng.gauss(cadence, cadence / 3)))
            when += timedelta(days=days)

    cur.execute("""
        CREATE TEMP TABLE visits (
            visit_id bigint, patient_id bigint, visit_date date, total_visit_sum numeric(12, 2),
            services_count integer, empty_reason_code text
        ) ON COMMIT DROP;
        CREATE TEMP TABLE services_rendered (
            patient_id bigint, visit_date date, service_category text,
            service_subcategory text, doctor_name text, line_total numeric(12, 2)
        ) ON COMMIT DROP;
    """)
    copy_rows(cur, "pg_temp.visits", visits)
    copy_rows(cur, "pg_temp.services_rendered", services)
    return {"seed": seed, "synthetic_patients": patient_count, "synthetic_visits": len(visits)}
