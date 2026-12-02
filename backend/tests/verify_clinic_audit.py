"""Acceptance checks for the clinic audit on a disposable ilfa_test_* database."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from backend.app.db import connect
from backend.app.etl.etl import run
from backend.app.etl.watcher import handle_file
from backend.app.llm.gigachat import Completion
from backend.app.llm.generator import generate_masked_draft
from backend.app.main import app
from backend.app.messaging.renderer import DEFAULT_BOOKING_URL
from backend.tests.verify_patient_identity import write_card


class ClinicAuditChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.getenv("PGDATABASE", "").startswith("ilfa_test_"):
            raise unittest.SkipTest("Requires a disposable ilfa_test_* database")
        settings = patch.dict(os.environ, {"MESSAGING_ADMIN_TOKEN": "local-audit-test-token", "MESSAGING_DRY_RUN": "true"})
        settings.start()
        cls.addClassCleanup(settings.stop)
        cls.client_context = TestClient(app, headers={"Authorization": "Bearer local-audit-test-token"})
        cls.client = cls.client_context.__enter__()
        cls.addClassCleanup(cls.client_context.__exit__, None, None, None)
        with connect() as db:
            if db.execute("SELECT EXISTS (SELECT 1 FROM patients)").fetchone()[0]:
                raise unittest.SkipTest("Requires an empty database. The acceptance script runs this suite separately.")

    def test_etl_no_failed_disk_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "inbox"
            inbox.mkdir()
            archive = inbox / "bad-cards.zip"
            with ZipFile(archive, "w") as data:
                data.writestr(".DS_Store", "ignore")
                data.writestr("a/empty.xlsx", "")
                data.writestr("b/bad.xlsx", "broken")
            result = handle_file(archive, root)
            self.assertFalse(archive.exists())
            self.assertFalse((root / "failed").exists())
            self.assertEqual(result["skipped_files"], 1)
            endpoint = f'/api/etl/import-batches/{result["import_batch_id"]}/errors'
            rows = self.client.get(endpoint).json()["items"]
            self.assertEqual(sum(row["files"] for row in rows), 2)
            self.assertIn("a/empty.xlsx", {example for row in rows for example in row["examples"]})
            res = self.client.post("/api/etl/upload", files={"file": ("unreadable.rar", b"broken")})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["statuses"], {"ERROR": 1})
            missing_date = write_card(root / "missing.xlsx", visit=None)
            res = self.client.post("/api/etl/upload", files={"file": (missing_date.name, missing_date.read_bytes())})
            rows = self.client.get(f'/api/etl/import-batches/{res.json()["import_batch_id"]}/errors').json()["items"]
            self.assertEqual(rows[0]["error_code"], "MISSING_VISIT_DATE")

    def test_clinic_settings_validation(self):
        payload = {"clinic_name": " Ильфа ", "booking_url": f" {DEFAULT_BOOKING_URL} ", "telegram_channel_url": " "}
        res = self.client.put("/api/settings/clinic", json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        saved = self.client.get("/api/settings/clinic").json()
        self.assertEqual(saved["booking_url"], DEFAULT_BOOKING_URL)
        self.assertEqual(saved["clinic_name"], "Ильфа")
        self.assertIsNone(saved["telegram_channel_url"])
        res = self.client.put("/api/settings/clinic", json={**payload, "booking_url": "http://example.invalid"})
        self.assertEqual(res.status_code, 422)
        self.assertEqual(set(res.json()["detail"]), {"field", "code", "message"})
        self.assertEqual(res.json()["detail"]["field"], "booking_url")

    def test_reminder_booking_url(self):
        for result, provider in (
            (Completion(f"Приглашаем согласовать время визита.\n{DEFAULT_BOOKING_URL}", None), "gigachat"),
            (Completion(None, "missing_key"), "template"),
        ):
            with patch("backend.app.llm.generator.request_reminder", return_value=result):
                text, selected, _ = generate_masked_draft(None, None, "DEFAULT")
            self.assertEqual(selected, provider)
            self.assertEqual(text.count(DEFAULT_BOOKING_URL), 1)
            self.assertTrue(text.endswith(DEFAULT_BOOKING_URL))
            self.assertLessEqual(len(text), 600)

    def test_roi_proportional_additivity(self):
        with TemporaryDirectory() as tmp, patch("backend.app.routers.etl.finish_upload_jobs"):
            for idx in range(5):
                card = write_card(Path(tmp) / f"audit-roi-{idx}.xlsx", name=f"Тест Пациент{idx}")
                self.assertEqual(run(card)["new_visits"], 1)
        with connect() as db:
            db.execute("DELETE FROM pipeline_jobs")
            rows = db.execute("SELECT patient_id FROM patients ORDER BY patient_id").fetchall()
            for idx, (pid,) in enumerate(rows[:4]):
                db.execute("INSERT INTO patient_analytics_mart (patient_id, business_segment) VALUES (%s,%s)", (pid, f"Группа {idx}"))
        args = {"audience": "all", "platform_monthly_cost_rub": 45000}
        base = self.client.post("/api/roi/simulate", json=args).json()
        segments = [f"Группа {idx}" for idx in range(4)] + ["UNSEGMENTED"]
        parts = [self.client.post("/api/roi/simulate", json={**args, "segment": seg}).json() for seg in segments]
        self.assertEqual(sum(p["target_patients"] for p in parts), base["target_patients"])
        self.assertAlmostEqual(sum(p["net_profit_rub"] for p in parts), base["net_profit_rub"], places=2)
        self.assertAlmostEqual(sum(p["allocated_fixed_cost_rub"] for p in parts), 45000, places=2)

    def test_queue_churn_sort(self):
        with connect() as db:
            ids = []
            for index, risk in enumerate((.42, None, .81, .64)):
                pid = db.execute(
                    "INSERT INTO patients (full_name_norm, first_name) VALUES (%s, 'АудитОчередь') RETURNING patient_id",
                    (f'аудит очередь {index}',),
                ).fetchone()[0]
                ids.append(pid)
                db.execute(
                    "INSERT INTO patient_analytics_mart (patient_id, churn_prob, churn_prob_30d) VALUES (%s,%s,%s)",
                    (pid, risk, 1-risk if risk is not None else None),
                )
        try:
            for horizon, expected in ((90, [.81, .64, .42, None]), (30, [.58, .36, .19, None])):
                response = self.client.get("/api/queue", params={
                    "horizon": horizon, "sort_by": "churn_prob", "sort_dir": "desc", "search": "АудитОчередь",
                })
                self.assertEqual(response.status_code, 200, response.text)
                rows = response.json()["items"]
                actual = [round(row["churn_prob"], 2) if row["churn_prob"] is not None else None for row in rows]
                self.assertEqual(actual, expected)
                self.assertTrue(all(row["churn_horizon_days"] == horizon for row in rows))
        finally:
            with connect() as db:
                db.execute("DELETE FROM patients WHERE patient_id = ANY(%s)", (ids,))

    def test_ml_uses_database_source(self):
        with TemporaryDirectory() as tmp, patch("backend.app.ml.metrics.ML_ARTIFACTS_DIR", Path(tmp)):
            metrics_path = Path(tmp) / "metrics.json"
            metrics_path.write_text(json.dumps({"data_source": "synthetic"}))
            before = self.client.get("/api/dashboard/metrics").json()
            self.assertFalse(before["is_demo_mode"])
            self.assertIsNone(before["metrics"])
            with connect() as db:
                pid = db.execute("INSERT INTO patients (full_name_norm, is_demo) VALUES ('аудит источник',false) RETURNING patient_id").fetchone()[0]
            try:
                after = self.client.get("/api/dashboard/metrics").json()
                self.assertEqual(after["data_source"], "real")
                self.assertFalse(after["is_demo_mode"])
                self.assertIsNone(after["metrics"])
                metrics_path.write_text(json.dumps({"data_source": "real", "catboost_roc_auc": .8}))
                quality = self.client.get("/api/dashboard/metrics").json()["metrics"]["quality_by_horizon"]
                self.assertEqual(set(quality), {"30", "90", "180"})
                self.assertEqual(quality["90"]["roc_auc"], .8)
            finally:
                with connect() as db:
                    db.execute("DELETE FROM patients WHERE patient_id = %s", (pid,))


if __name__ == "__main__":
    unittest.main()
