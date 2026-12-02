"""Verify Docker/deploy completeness and time-local Cold Start features."""
from datetime import date, timedelta
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from backend.app.analytics.patient_card import horizon_outlooks, visit_outlook, visit_verdict
from backend.app.ml.train_hurdle import add_peer_interval_ratio, build_leak_free_datasets, constrain_risk
from backend.app.paths import PROJECT_DIR
from backend.app.messaging.renderer import DEFAULT_BOOKING_URL


class LaunchSimulationTests(unittest.TestCase):
    def test_required_deploy_files_exist(self):
        required = [
            "docker-compose.yml",
            ".gitignore",
            ".dockerignore",
            ".env.example",
            "backend/Dockerfile",
            "backend/requirements.txt",
            "backend/sql/schema.sql",
            "frontend/Dockerfile",
            "frontend/.dockerignore",
            "frontend/nginx.conf",
            "frontend/package.json",
            "frontend/package-lock.json",
            "scripts/audit_xls.py",
            "backend/app/ml/benchmark.py",
            "docs/validation-90d.md",
        ]
        for rel in required:
            self.assertTrue((PROJECT_DIR / rel).is_file(), f"Missing critical deployment file: {rel}")

    def test_cold_start_uses_only_peers_at_the_same_cutoff(self):
        first, second = date(2026, 3, 1), date(2026, 6, 30)
        frame = pd.DataFrame(
            [(first, 30.0, 20, 0.67), (first, 32.0, 25, 0.78), (first, 0.0, 62, 0.0),
             (second, 60.0, 20, 0.33), (second, 0.0, 62, 0.0)],
            columns=["cutoff_date", "median_gap_days", "recency_days_paid", "recency_to_interval_ratio"],
        )
        frame["last_service_category"] = "Ортодонтия"
        self.assertEqual(add_peer_interval_ratio(frame)["peer_interval_ratio"].tolist(), [0.67, 0.78, 2.0, 0.33, 1.033])

    def test_each_horizon_uses_completed_outcome_windows(self):
        first, end = date(2025, 1, 1), date(2026, 9, 28)
        cur = Mock()
        cur.execute.return_value.fetchone.return_value = (first, end)

        def snapshot(cursor, cutoff, split, horizon):
            return pd.DataFrame({"cutoff_date": [cutoff]})

        for horizon in (30, 90, 180):
            with patch("backend.app.ml.train_hurdle.fetch_snapshot", side_effect=snapshot):
                train, valid, refit, _ = build_leak_free_datasets(cur, horizon_days=horizon)
            validation_date = valid["cutoff_date"].iloc[0]
            followup = timedelta(days=horizon)
            self.assertEqual(validation_date + followup, end)
            self.assertLessEqual(train["cutoff_date"].max() + followup, validation_date)
            self.assertEqual(refit["cutoff_date"].max() + followup, end)

    def test_additional_risks_preserve_the_90_day_estimate(self):
        anchor = np.array([0.0, 0.3, 0.8, 1.0])
        raw = np.array([0.5, 0.6, 0.5, 0.9])
        np.testing.assert_array_equal(constrain_risk(30, raw, anchor), [0.5, 0.6, 0.8, 1.0])
        np.testing.assert_array_equal(constrain_risk(180, raw, anchor), [0.0, 0.3, 0.5, 0.9])

    def test_outlook_explains_cadence_and_reports_uncertainty(self):
        as_of = date(2026, 9, 28)
        frequent = visit_outlook(0.1, "catboost_hurdle", as_of, as_of - timedelta(days=3), 7, 8)
        overdue = visit_outlook(0.98, "catboost_hurdle", as_of, as_of - timedelta(days=370), 7, 8)
        uncertain = visit_outlook(0.55, "catboost_hurdle", as_of, None, None, 0)
        self.assertEqual(frequent["verdict"], "Очень вероятно, что придёт")
        self.assertIn("привычный график", frequent["explanation"])
        self.assertEqual(overdue["verdict"], "Крайне маловероятно, что придёт")
        self.assertIn("370 дн.", overdue["explanation"])
        self.assertIn("Пока неясно", uncertain["verdict"])
        self.assertIn("нет платных визитов", uncertain["explanation"])

    def test_labels_and_reasons_follow_each_published_forecast(self):
        self.assertEqual(visit_verdict(0.15), "Скорее придёт")
        self.assertEqual(visit_verdict(0.4), "Пока неясно")
        self.assertEqual(visit_verdict(0.6), "Пока неясно")
        self.assertEqual(visit_verdict(0.61), "Скорее не придёт")
        self.assertEqual(visit_verdict(0.9), "Крайне маловероятно, что придёт")
        outlook = {"model_explanation": "Главный фактор — давность последнего визита.", "is_baseline": False}
        profile = {
            "churn_prob_30d": 0.8, "churn_prob": 0.25, "churn_prob_180d": 0.25,
            "horizon_shap_reasons": {
                "30": {"factor": {"feature": "empty_visit_ratio", "label_ru": "Доля пустых визитов", "impact": 0.2}},
                "180": {"aligned_to_90d": True},
            },
        }
        short, middle, long = horizon_outlooks(profile, outlook)
        self.assertEqual([short["days"], middle["days"], long["days"]], [30, 90, 180])
        self.assertEqual(short["verdict"], "Скорее не придёт")
        self.assertIn("доля записей без услуг", short["reason"])
        self.assertEqual(middle["reason"], outlook["model_explanation"])
        self.assertIn("согласован с оценкой на 90 дней", long["reason"])
        self.assertIn(outlook["model_explanation"], long["reason"])
        profile["churn_prob_180d"] = None
        self.assertEqual(horizon_outlooks(profile, outlook)[2], {
            "days": 180, "verdict": "Недостаточно данных", "reason": None,
        })


@unittest.skipUnless(os.getenv("ILFA_TEST_API_URL"), "Requires a fresh, running synthetic demo")
class DemoFlowTests(unittest.TestCase):
    def request(self, path, method="GET", payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        url = f"{os.environ['ILFA_TEST_API_URL'].rstrip('/')}/api{path}"
        req = Request(url, data=body, method=method, headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=15) as res:
            return json.load(res)

    def test_approval_preview_and_appointment(self):
        queue = self.request("/patients/queue")["items"]
        profile = self.request(f"/patients/{queue[0]['patient_id']}")
        self.assertTrue(profile["is_demo"])
        self.assertGreaterEqual(profile["churn_prob_30d"], profile["churn_prob"])
        self.assertGreaterEqual(profile["churn_prob"], profile["churn_prob_180d"])
        self.assertTrue(profile["next_action"])
        self.assertTrue(profile["visit_history"])

        patient_id = profile["patient_id"]
        admin = f"/patients/{patient_id}"
        preview = f"/demo/patients/{patient_id}"
        previous = self.request(preview)
        self.assertEqual(set(previous), {
            "first_name", "reminder", "visits", "appointment_requested_at", "booking_url", "telegram_channel_url",
        })
        self.assertIn(previous["booking_url"], (DEFAULT_BOOKING_URL, "https://example.invalid/booking"))
        self.assertEqual(previous["telegram_channel_url"], "https://example.invalid/telegram")
        self.assertTrue(previous["visits"])
        self.assertEqual(set(previous["visits"][0]), {"visit_date", "categories"})
        draft = self.request(f"{admin}/draft", "POST", {"force": True})
        self.assertEqual(draft["status"], "DRAFT")
        self.assertEqual(self.request(preview)["reminder"], previous["reminder"])

        text = "Здравствуйте, [ИМЯ]! Приглашаем вас на плановый осмотр в Ильфу."
        approved = self.request(
            f"/messages/{draft['message_id']}", "PATCH", {"status": "APPROVED", "body_text": text},
        )
        self.assertTrue(approved["body_text"].endswith(previous["booking_url"]))
        self.assertEqual(self.request(preview)["reminder"], approved["body_text"])
        self.assertEqual(self.request(f"{admin}/draft", "POST", {"force": True})["status"], "DRAFT")
        self.assertEqual(self.request(preview)["reminder"], approved["body_text"])
        first_request = self.request(f"{preview}/appointments", "POST")
        self.assertEqual(self.request(f"{preview}/appointments", "POST"), first_request)
        self.assertEqual(self.request(preview)["appointment_requested_at"], first_request["requested_at"])
        requests = [row for row in self.request("/demo/appointments")["items"] if row["patient_id"] == patient_id]
        self.assertEqual([row["requested_at"] for row in requests], [first_request["requested_at"]])
        with self.assertRaises(HTTPError) as unknown:
            self.request("/demo/patients/0")
        self.assertEqual(unknown.exception.code, 404)
        unknown.exception.close()
        with self.assertRaises(HTTPError) as unknown:
            self.request("/demo/patients/0/appointments", "POST")
        self.assertEqual(unknown.exception.code, 404)
        unknown.exception.close()

    def test_dashboard_journey_matches_filtered_patient_queue(self):
        for journey in ("prosthetics", "implants", "orthodontics"):
            with self.subTest(journey=journey):
                summary = self.request(f"/dashboard/journey?journey={journey}")
                self.assertEqual(len(summary["steps"]), 3)
                ids = []
                while True:
                    queue = self.request(f"/patients/queue?journey={journey}&limit=200&offset={len(ids)}")
                    self.assertEqual(queue["cutoff"], summary["cutoff"])
                    ids.extend(patient["patient_id"] for patient in queue["items"])
                    if not queue["has_more"]:
                        break
                self.assertEqual(len(set(ids)), summary["count"])

    def test_card_recommends_known_price_and_explains_prediction(self):
        first_page = self.request("/patients/queue?limit=1&sort=risk_low")
        second_page = self.request("/patients/queue?limit=1&sort=risk_low&offset=1")
        self.assertTrue(first_page["has_more"])
        first, second = first_page["items"][0], second_page["items"][0]
        self.assertNotEqual(first["patient_id"], second["patient_id"])
        self.assertLessEqual(first["churn_prob"], second["churn_prob"])
        search = self.request(f"/patients/queue?search={first['patient_id']}")
        self.assertEqual([p["patient_id"] for p in search["items"]], [first["patient_id"]])
        number = self.request("/patients/queue?search=25")
        self.assertEqual([p["patient_id"] for p in number["items"]], [25])

        detail = self.request(f"/patients/{first['patient_id']}")
        self.assertTrue(detail["visit_outlook"]["verdict"])
        self.assertTrue(detail["visit_outlook"]["explanation"])
        self.assertEqual(first["visit_verdict_90d"], detail["visit_outlook"]["verdict"])
        horizons = detail["visit_outlook"]["horizons"]
        self.assertEqual([horizon["days"] for horizon in horizons], [30, 90, 180])
        self.assertTrue(all(horizon["verdict"] and horizon["reason"] for horizon in horizons))
        self.assertTrue(all("%" not in horizon["verdict"] + horizon["reason"] for horizon in horizons))
        recommendations = detail["service_recommendations"]
        self.assertTrue(recommendations)
        self.assertTrue(any(item["price"]["rub"] > 0 for item in recommendations if item["price"]["rub"] is not None))


if __name__ == "__main__":
    unittest.main()
