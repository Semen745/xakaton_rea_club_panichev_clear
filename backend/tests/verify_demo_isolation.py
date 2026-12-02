"""Regression checks against an empty, disposable PostgreSQL database."""
from contextlib import contextmanager, ExitStack
from datetime import date
import os
import unittest
from unittest.mock import patch

from backend.app.db import connect, ensure_schema
from backend.app.etl.classify import HYG
from backend.app.routers import dashboard, patients, roi


class DemoIsolationTests(unittest.TestCase):
    def setUp(self):
        if not os.getenv("PGDATABASE", "").startswith("ilfa_test_") or os.getenv("DATABASE_URL"):
            self.skipTest("Requires a disposable ilfa_test_* database")
        self.db = connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        with self.db.cursor() as cur:
            ensure_schema(cur)
        if self.db.execute("SELECT EXISTS (SELECT 1 FROM patients)").fetchone()[0]:
            self.skipTest("Requires an empty database")
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)

        @contextmanager
        def test_connection():
            # The savepoint rolls back scoped temp tables after each API request.
            with self.db.transaction(force_rollback=True):
                yield self.db

        for router in (dashboard, patients, roi):
            fixtures.enter_context(patch.object(router, "connect", test_connection))

    def patient(self, name, amount, *, demo=False, identity=None, day=date(2026, 9, 30)):
        pid = self.db.execute("""
            INSERT INTO patients (full_name_norm, first_name, is_demo, identity_source)
            VALUES (%s, %s, %s, %s) RETURNING patient_id
        """, (name, name, demo, identity)).fetchone()[0]
        visit_id = self.db.execute("""
            INSERT INTO visits (source_filename, source_sha256, patient_id, visit_date, total_visit_sum, services_count)
            VALUES (%s, %s, %s, %s, %s, 1) RETURNING visit_id
        """, (name, name, pid, day, amount)).fetchone()[0]
        self.db.execute("""
            INSERT INTO doctors (doctor_name) VALUES ('Test doctor') ON CONFLICT DO NOTHING
        """)
        self.db.execute("""
            INSERT INTO services_rendered (patient_id, visit_id, visit_date, source_row,
                                          raw_service_name, service_category, line_total, doctor_name)
            VALUES (%s, %s, %s, 1, 'Test', %s, %s, 'Test doctor')
        """, (pid, visit_id, day, HYG, amount))
        self.db.execute("""
            INSERT INTO patient_analytics_mart (patient_id, business_segment, ltv_actual)
            VALUES (%s, %s, %s)
        """, (pid, name, amount))
        return pid

    def check_totals(self, source, mixed, amount):
        cohorts = roi.roi_cohorts()
        simulation = roi.simulate_roi(roi.RoiRequest(audience="all"))
        overview = dashboard.dashboard_overview(None, None, None)
        portfolio = dashboard.dashboard_portfolio(None, None, None)
        for payload in (cohorts, simulation, overview, portfolio):
            self.assertEqual(payload["data_source"], source)
            self.assertEqual(payload["has_mixed_demo_rows"], mixed)
        self.assertEqual(sum(row["patients"] for row in cohorts["rows"]), 1)
        self.assertEqual(sum(row["amount"] for row in cohorts["rows"]), amount)
        self.assertEqual(simulation["target_patients"], 1)
        self.assertEqual(simulation["avg_check_rub"], amount)
        self.assertEqual(overview["unique_patients"], 1)
        self.assertEqual(overview["total_revenue"], amount)
        self.assertEqual(sum(row["amount"] for row in portfolio["categories"]), amount)
        self.assertEqual(sum(row["amount"] for row in portfolio["subcategories"]), amount)
        self.assertEqual(sum(row["amount"] for row in portfolio["doctors_top"]), amount)
        self.assertEqual(sum(row["patients"] for row in portfolio["segments_rfm"]), 1)
        self.assertEqual(dashboard.executive_overview(None)["period"]["current"], (amount, 1))

    def test_mixed_history_excludes_demo_and_telegram_fixtures(self):
        real = self.patient("Real", 20_000)
        demo = self.patient("Demo", 50_000, demo=True)
        self.patient("Telegram", 80_000, identity="telegram-link-test")
        self.check_totals("real", True, 20_000)
        queue = patients.patients_queue(trigger=None, segment=None, min_risk=0, limit=50, offset=0, search=None)["items"]
        self.assertEqual([row["patient_id"] for row in queue], [real])
        self.assertEqual(patients.patient_detail(demo)["patient_id"], demo)

    def test_demo_only_still_works_and_date_filter_excludes_other_periods(self):
        self.patient("Demo", 50_000, demo=True)
        self.check_totals("demo", False, 50_000)
        start, end = date(2026, 9, 1), date(2026, 9, 29)
        self.assertEqual(dashboard.dashboard_overview(start, end, None)["total_revenue"], 0)
        portfolio = dashboard.dashboard_portfolio(None, start, end)
        self.assertFalse(any(row["amount"] for row in portfolio["categories"]))
        self.assertEqual(portfolio["subcategories"], [])
        self.assertEqual(portfolio["doctors_top"], [])

    def test_segment_profit_adds_up_to_full_audience(self):
        self.patient("First", 12_345)
        self.patient("Second", 67_891)
        whole = roi.simulate_roi(roi.RoiRequest(audience="all"))["net_profit_rub"]
        parts = sum(
            roi.simulate_roi(roi.RoiRequest(audience="all", segment=name))["net_profit_rub"]
            for name in ("First", "Second")
        )
        self.assertAlmostEqual(parts, whole, delta=1)
