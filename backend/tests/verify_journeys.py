"""Regression checks for date boundaries and distinct patient counts on temporary tables."""
from datetime import date, timedelta
import unittest

from backend.app.analytics.journeys import HISTORY, journey_overview, journey_params
from backend.app.db import connect
from backend.app.etl.classify import IMPL, ORTH, PROS


class TestJourneys(unittest.TestCase):
    def test_cutoff_and_reopened_treatment(self):
        cutoff = date(2026, 6, 30)
        with connect() as db, db.cursor() as cur:
            cur.execute("SET LOCAL search_path = pg_temp,pg_catalog")
            cur.execute("CREATE TEMP TABLE visits (visit_date date)")
            cur.execute("INSERT INTO visits VALUES (%s)", (cutoff,))
            cur.execute("""CREATE TEMP TABLE services_rendered (
                patient_id int, visit_date date, visit_id int, line_total numeric,
                service_category text, service_subcategory text, raw_service_name text)""")
            temp, final = "Временная конструкция", "Постоянная конструкция"
            placement = "Установка импланта"
            active, finished = "Активация и контроль", "Снятие и ретенция"
            days = journey_params("orthodontics")["min_days"]
            fixtures = [
                (1, 45, PROS, temp), (2, 47, PROS, temp), (2, 46, PROS, temp),
                (3, 50, PROS, temp), (3, 48, PROS, final),
                (4, 70, PROS, final), (4, 60, PROS, temp),
                (5, 90, IMPL, placement), (6, 270, IMPL, placement), (7, 271, IMPL, placement),
                (8, 89, IMPL, placement), (9, 100, IMPL, placement), (9, 100, PROS, final),
                (10, days, ORTH, active), (11, days - 1, ORTH, active),
                (12, days + 10, ORTH, active), (12, days, ORTH, finished),
            ]
            cur.executemany("INSERT INTO services_rendered VALUES (%s,%s,%s,100,%s,%s,%s)", [
                (pid, cutoff - timedelta(days=age), idx, cat, f"{cat} / {stage}", stage)
                for idx, (pid, age, cat, stage) in enumerate(fixtures)])
            for route, ids in [("prosthetics", [2, 4]), ("implants", [5, 6, 7]), ("orthodontics", [10])]:
                with self.subTest(route=route):
                    summary = journey_overview(cur, route)
                    self.assertEqual(summary["cutoff"], cutoff)
                    self.assertEqual(summary["count"], len(ids))
                    rows = cur.execute(HISTORY + "SELECT patient_id FROM delayed ORDER BY 1", journey_params(route))
                    self.assertEqual([r[0] for r in rows], ids)
                    self.assertEqual(len(summary["steps"]), 3)


if __name__ == "__main__":
    unittest.main()
