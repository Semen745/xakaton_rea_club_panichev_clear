"""Regression checks for treatment follow-up and return to the base RFM segment."""
from datetime import date, timedelta
from unittest import TestCase

from backend.app.analytics.triggers import apply_triggers, evaluate_patient_trigger
from backend.app.db import connect, ensure_schema
from backend.app.etl.classify import DIAG, ENDO, IMPL, PROS, THER, classify_subcategory

CUTOFF = date(2026, 9, 28)


def service(age, category, stage="Базовое"):
    return CUTOFF - timedelta(days=age), category, f"{category} / {stage}"


class TriggerTests(TestCase):
    def trigger(self, rows):
        return evaluate_patient_trigger(CUTOFF, "U", rows)["trigger_code"]

    def test_implant_retains_overdue_case_until_final_prosthetics(self):
        placement = "Установка импланта"
        crown = "Постоянная конструкция"
        for age in (90, 270, 271, 600):
            with self.subTest(age=age):
                self.assertEqual(self.trigger([service(age, IMPL, placement)]), "IMPLANT_NO_CROWN")
        self.assertIsNone(self.trigger([service(89, IMPL, placement)]))
        self.assertIsNone(self.trigger([service(300, IMPL, placement), service(299, PROS, crown)]))

    def test_endo_same_day_and_later_completion(self):
        endo = service(60, ENDO)
        for category, stage in ((PROS, "Постоянная конструкция"), (THER, "Восстановление зуба")):
            for age in (60, 59):
                with self.subTest(category=category, age=age):
                    self.assertIsNone(self.trigger([endo, service(age, category, stage)]))
        for category, stage in (
            (PROS, "Временная конструкция"),
            (PROS, "Подготовка к протезированию"),
            (THER, "Временное восстановление"),
            (THER, "Базовое"),
        ):
            self.assertEqual(self.trigger([endo, service(59, category, stage)]), "ENDO_FOLLOWUP")
        self.assertEqual(self.trigger([service(61, PROS, "Постоянная конструкция"), endo]), "ENDO_FOLLOWUP")

    def test_temporary_and_preparatory_work_have_separate_stages(self):
        for name, category, stage in (
            ("Композитная реставрация зуба", THER, "Восстановление зуба"),
            ("Временная пломба", THER, "Временное восстановление"),
            ("Препарирование под коронку", PROS, "Подготовка к протезированию"),
            ("Постоянная циркониевая коронка", PROS, "Постоянная конструкция"),
        ):
            self.assertEqual(classify_subcategory(name, category), f"{category} / {stage}")

    def test_diagnostics_age_window(self):
        for age in (22, 90):
            self.assertEqual(self.trigger([service(age, DIAG)]), "DIAG_NO_TREATMENT")
        for age in (21, 91, 365):
            self.assertIsNone(self.trigger([service(age, DIAG)]))
        self.assertIsNone(self.trigger([service(30, DIAG), service(28, THER, "Восстановление зуба")]))


class SegmentTests(TestCase):
    def test_standalone_trigger_refresh_restores_rfm_after_completion(self):
        with connect() as db, db.cursor() as cur:
            ensure_schema(cur)
            cur.execute("SET LOCAL search_path = pg_temp, ilfa, pg_catalog")
            cur.execute("CREATE TEMP TABLE visits (visit_date date)")
            cur.execute("INSERT INTO visits VALUES (%s)", (CUTOFF,))
            cur.execute("CREATE TEMP TABLE patients (patient_id bigint PRIMARY KEY, gender char(1))")
            cur.execute("INSERT INTO patients VALUES (1, 'U')")
            cur.execute("""CREATE TEMP TABLE services_rendered (
                row_id bigint GENERATED ALWAYS AS IDENTITY, patient_id bigint,
                visit_date date, service_category text, service_subcategory text)""")
            cur.execute("""CREATE TEMP TABLE patient_analytics_mart (
                patient_id bigint PRIMARY KEY, rfm_code text, paid_visits int, recency_days int,
                business_segment text, unfinished_treatment_flag bool, trigger_code text,
                trigger_reason text, next_best_service text, recommended_tone text, updated_at timestamptz)""")
            cur.execute("""INSERT INTO patient_analytics_mart
                (patient_id, rfm_code, paid_visits, recency_days, business_segment)
                VALUES (1, 'R4F3M5', 3, 60, 'VIP-лояльные')""")
            cur.execute("INSERT INTO services_rendered (patient_id, visit_date, service_category, service_subcategory) VALUES (1,%s,%s,%s)",
                        service(60, ENDO))
            apply_triggers(cur)
            snapshot = "SELECT business_segment, unfinished_treatment_flag, trigger_code FROM patient_analytics_mart"
            self.assertEqual(cur.execute(snapshot).fetchone(), ("Незавершённое лечение", True, "ENDO_FOLLOWUP"))
            cur.execute("INSERT INTO services_rendered (patient_id, visit_date, service_category, service_subcategory) VALUES (1,%s,%s,%s)",
                        service(60, THER, "Восстановление зуба"))
            for _ in range(2):
                apply_triggers(cur)
                self.assertEqual(cur.execute(snapshot).fetchone(), ("VIP-лояльные", False, None))
            db.rollback()
