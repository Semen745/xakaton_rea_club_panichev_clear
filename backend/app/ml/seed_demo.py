"""Populate an empty database with fictional visits and calculate the demo dashboard."""
import json
import os

from ..db import ADVISORY_LOCK_ETL, connect, ensure_schema
from ..orchestrator import recalculate_all_now
from ..paths import ML_ARTIFACTS_DIR, PROJECT_DIR
from .demo_data import load_demo


def prepare_demo():
    with connect() as db, db.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_ETL,))
        ensure_schema(cur)
        if cur.execute("""
            SELECT EXISTS (SELECT 1 FROM ilfa.visits WHERE source_filename NOT LIKE 'demo-visit-%')
        """).fetchone()[0]:
            raise SystemExit("Demo requires a separate empty or demo-only database.")
        if not cur.execute("SELECT EXISTS (SELECT 1 FROM ilfa.visits)").fetchone()[0]:
            load_demo(cur)
            cur.execute("""
                INSERT INTO ilfa.patients (full_name_norm, first_name, first_visit_date, last_visit_date, is_demo)
                SELECT 'Демо пациент ' || patient_id, 'Демо ' || patient_id,
                       MIN(visit_date), MAX(visit_date), true
                FROM pg_temp.visits
                GROUP BY patient_id
                ORDER BY patient_id;

                INSERT INTO ilfa.doctors (doctor_name)
                SELECT DISTINCT doctor_name FROM pg_temp.services_rendered ORDER BY doctor_name;

                INSERT INTO ilfa.visits (source_filename, source_sha256, source_visit_no, visit_date,
                                         patient_id, total_visit_sum, reported_total, services_count, empty_reason_code)
                SELECT 'demo-visit-' || v.visit_id, encode(sha256(convert_to('demo-visit-' || v.visit_id, 'UTF8')), 'hex'),
                       v.visit_id::text, v.visit_date, p.patient_id, v.total_visit_sum, v.total_visit_sum,
                       v.services_count, v.empty_reason_code
                FROM pg_temp.visits v
                JOIN ilfa.patients p ON p.full_name_norm = 'Демо пациент ' || v.patient_id
                ORDER BY v.visit_id;

                INSERT INTO ilfa.services_rendered (visit_id, patient_id, visit_date, source_row, raw_service_name,
                                                    service_category, service_subcategory, doctor_name, unit_price, line_total)
                SELECT v.visit_id, v.patient_id, v.visit_date, 1, s.service_subcategory,
                       s.service_category, s.service_subcategory, s.doctor_name, s.line_total, s.line_total
                FROM pg_temp.services_rendered s
                JOIN pg_temp.visits t USING (patient_id, visit_date)
                JOIN ilfa.visits v ON v.source_filename = 'demo-visit-' || t.visit_id;
            """)

        cur.execute("""
            UPDATE ilfa.patients p SET is_demo = true
            WHERE NOT p.is_demo AND EXISTS (
                SELECT 1 FROM ilfa.visits v WHERE v.patient_id = p.patient_id
            )
        """)
        cur.execute(
            """UPDATE ilfa.clinic_settings SET booking_url = COALESCE(NULLIF(booking_url, ''), %s),
                      telegram_channel_url = COALESCE(NULLIF(telegram_channel_url, ''), %s)
               WHERE singleton""",
            ("https://example.invalid/booking", "https://example.invalid/telegram"),
        )
        has_scores = cur.execute("""
            SELECT EXISTS (
                SELECT 1 FROM ilfa.patient_analytics_mart
                WHERE churn_90d_method = 'catboost_hurdle' AND horizon_shap_reasons IS NOT NULL
            )
        """).fetchone()[0]

    metrics_file = ML_ARTIFACTS_DIR / "metrics.json"
    try:
        metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
        is_current = {"horizons", "catboost_ece", "risk_capped_segments"} <= metrics.keys()
    except (FileNotFoundError, ValueError):
        is_current = False
    if not has_scores or not is_current:
        bundle = ML_ARTIFACTS_DIR / "demo"
        if not (bundle / "metrics.json").is_file():
            bundle = PROJECT_DIR / "artifacts" / "ml" / "demo"
        result = recalculate_all_now(bundle)
        if result["ml"]["mode"] != "catboost_hurdle":
            raise RuntimeError("The local demo expects a trained CatBoost model.")

    if os.getenv("MESSAGING_DRY_RUN", "true").lower() != "false":
        with connect() as db, db.cursor() as cur:
            cur.execute("""
                INSERT INTO patient_contacts_private
                    (patient_id, email, consent_pdn, consent_marketing, email_status, preferred_channel, source)
                SELECT m.patient_id, 'demo-' || m.patient_id || '@example.invalid',
                       true, true, 'VALID', 'email', 'demo'
                FROM patient_analytics_mart m JOIN patients p USING (patient_id)
                WHERE p.is_demo AND m.trigger_code IS NOT NULL
                ORDER BY m.priority_score DESC NULLS LAST, m.patient_id
                LIMIT 12
                ON CONFLICT (patient_id) DO NOTHING
            """)



if __name__ == "__main__":
    os.environ.pop("LLM_BASE_URL", None)
    prepare_demo()
    print("Demo data is ready. Open http://127.0.0.1:3000/")
