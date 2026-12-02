"""End-to-end architecture checks: 7 clinical triggers, associations, LLM 152-FZ safety, ROI, pilot, FastAPI routes."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from backend.app.analytics.associations import compute_rules_from_baskets, refresh_associations
from backend.app.analytics.triggers import evaluate_patient_trigger
from backend.app.etl.classify import DIAG, ENDO, HYG, IMPL, KIDS, ORTH, PERIO, PROS, THER
from backend.app.llm.generator import FALLBACK_TEMPLATES, format_reminder, has_stop_words, render_local_name
from backend.app.pilot import analyse_outcomes, assign_patients
from backend.app.analytics.roi_calc import calculate_roi_scenario


class ArchitectureTests(unittest.TestCase):
    def test_seven_clinical_triggers_priority(self):
        as_of = date(2026, 9, 30)
        # 1. IMPLANT_NO_CROWN beats ORTHO_CONTROL
        r1 = evaluate_patient_trigger(
            as_of, "U",
            [(date(2026, 5, 1), IMPL, f"{IMPL} / Установка импланта"), (date(2026, 6, 1), ORTH, f"{ORTH} / Старт лечения")],
        )
        self.assertEqual(r1["trigger_code"], "IMPLANT_NO_CROWN")
        self.assertTrue(r1["unfinished_treatment_flag"])
        self.assertEqual(r1["recommended_tone"], "care_neutral")

        # 2. ORTHO_CONTROL (60d+)
        r2 = evaluate_patient_trigger(as_of, "F", [(date(2026, 7, 1), ORTH, f"{ORTH} / Активация и контроль")])
        self.assertEqual(r2["trigger_code"], "ORTHO_CONTROL")

        # 3. ENDO_FOLLOWUP (>45d)
        r3 = evaluate_patient_trigger(as_of, "M", [(date(2026, 8, 1), ENDO, f"{ENDO} / Базовое")])
        self.assertEqual(r3["trigger_code"], "ENDO_FOLLOWUP")

        # 4. DIAG_NO_TREATMENT (>21d)
        r4 = evaluate_patient_trigger(as_of, "F", [(date(2026, 9, 1), DIAG, f"{DIAG} / Базовое")])
        self.assertEqual(r4["trigger_code"], "DIAG_NO_TREATMENT")

        # 5. HYGIENE_OVERDUE (>180d)
        r5 = evaluate_patient_trigger(as_of, "M", [(date(2026, 3, 1), HYG, f"{HYG} / Базовое")])
        self.assertEqual(r5["trigger_code"], "HYGIENE_OVERDUE")

        # 6. PERIO_SUPPORT (>120d)
        r6 = evaluate_patient_trigger(as_of, "F", [(date(2026, 5, 1), PERIO, f"{PERIO} / Базовое")])
        self.assertEqual(r6["trigger_code"], "PERIO_SUPPORT")

        # 7. KIDS_CHECKUP (>150d) + parent tone
        r7 = evaluate_patient_trigger(as_of, "U", [(date(2026, 4, 1), KIDS, f"{KIDS} / Базовое")])
        self.assertEqual(r7["trigger_code"], "KIDS_CHECKUP")
        self.assertEqual(r7["recommended_tone"], "care_neutral_parent")

    def test_associations_rules(self):
        baskets = [
            {THER, HYG}, {THER, HYG}, {THER, HYG},
            {ORTH, DIAG}, {ORTH, DIAG}, {IMPL, PROS}, {IMPL, PROS},
        ]
        rules = compute_rules_from_baskets(baskets, min_support=0.1, min_confidence=0.5, min_lift=1.2)
        pairs = {(r["antecedent"], r["consequent"]) for r in rules}
        self.assertIn((THER, HYG), pairs)
        self.assertIn((IMPL, PROS), pairs)

    def test_associations_use_later_visit_dates_and_deduplicate_reversals(self):
        day = date(2026, 2, 1)
        rows = [
            (patient, day + timedelta(days=offset), category)
            for patient in range(15)
            for offset, category in enumerate((HYG, THER, HYG))
        ]
        rows.extend((15, day, category) for category in (HYG, THER))
        rows.extend((patient, day, DIAG) for patient in range(16, 46))
        cur = Mock()
        cur.execute.side_effect = [rows, []]
        rules = refresh_associations(cur)
        self.assertEqual(len(rules), 1)
        self.assertEqual({rules[0]["antecedent"], rules[0]["consequent"]}, {HYG, THER})
        self.assertEqual(rules[0]["pair_patients"], 15)

    def test_llm_templates_and_stop_words(self):
        required_keys = {
            "IMPLANT_NO_CROWN", "ORTHO_CONTROL", "ENDO_FOLLOWUP",
            "DIAG_NO_TREATMENT", "HYGIENE_OVERDUE", "PERIO_SUPPORT", "KIDS_CHECKUP", "DEFAULT",
        }
        self.assertTrue(required_keys <= set(FALLBACK_TEMPLATES.keys()))
        for code, body in FALLBACK_TEMPLATES.items():
            tpl = format_reminder(body)
            self.assertIn("[ИМЯ]", tpl, f"Missing [ИМЯ] placeholder in {code}")
            self.assertFalse(has_stop_words(tpl), f"Stop word detected in {code}")
        self.assertTrue(has_stop_words("Только сегодня скидка 20%!"))
        self.assertEqual(render_local_name("Здравствуйте, [ИМЯ]!", "Алексей"), "Здравствуйте, Алексей!")
        self.assertEqual(render_local_name("Здравствуйте, [ИМЯ]!", None), "Здравствуйте!")

    def test_roi_and_pilot_math(self):
        roi = calculate_roi_scenario(500, 21375.97, 12.0, 65.0, 42.0, 25000.0)
        self.assertEqual(roi["expected_returned"], 60.0)
        self.assertGreater(roi["net_profit_rub"], 400_000)
        self.assertGreater(roi["roi_pct"], 500)

        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            elig = d / "eligible.csv"
            elig.write_text("patient_id,scenario\nP1,ortho\nP2,ortho\nP3,ortho\nP4,ortho\n", encoding="utf-8")
            assign_csv = d / "assign.csv"
            n = assign_patients(elig, "ortho", date(2026, 12, 1), 42, assign_csv)
            self.assertEqual(n, 4)

    def test_fastapi_nine_routes_contract(self):
        try:
            from backend.app.main import app
        except ImportError:
            self.skipTest("fastapi not installed in test sandbox")
        paths = set(app.openapi()["paths"])
        expected = {
            "/api/dashboard/overview",
            "/api/dashboard/portfolio",
            "/api/patients/queue",
            "/api/patients/{patient_id}",
            "/api/patients/{patient_id}/draft",
            "/api/messages/{msg_id}",
            "/api/etl/upload",
            "/api/etl/logs",
            "/api/roi/simulate",
        }
        self.assertTrue(expected <= paths, f"Missing routes: {expected - paths}")


if __name__ == "__main__":
    unittest.main()
