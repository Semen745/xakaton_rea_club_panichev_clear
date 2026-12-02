"""Publish PII-free aggregates (quality.json) and controlled-vocabulary catalogue (service_catalog.csv)."""
import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path

from ..db import connect
from .classify import OTHER, classify


def export(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    with connect() as db, db.cursor() as cur:
        def row(sql):
            cur.execute(sql)
            return dict(zip([d.name for d in cur.description], cur.fetchone()))

        def records(sql):
            cur.execute(sql)
            return [dict(zip([d.name for d in cur.description], r)) for r in cur.fetchall()]

        report = {}
        report["visits"] = row(
            """SELECT count(*) AS total, min(visit_date) AS earliest, max(visit_date) AS latest,
                count(*) FILTER (WHERE services_count = 0) AS empty_cards,
                count(*) FILTER (WHERE total_visit_sum = 0) AS zero_with_services,
                count(*) FILTER (WHERE total_visit_sum < 0) AS negative_with_services,
                count(*) FILTER (WHERE total_visit_sum > 0) AS positive_with_services,
                count(*) FILTER (WHERE reported_total IS NOT NULL) AS stated_total_available,
                sum(total_visit_sum) AS summed_visit_amount,
                max(services_count) AS max_lines
            FROM visits"""
        )
        report["patients"] = row(
            """SELECT count(*) AS total,
                count(*) FILTER (WHERE phone_norm IS NULL) AS missing_phone,
                count(*) FILTER (WHERE gender = 'U') AS unknown_gender,
                (SELECT count(*) FROM shared_phone_private) AS shared_phones
            FROM patients"""
        )
        report["lines"] = row(
            """SELECT count(*) AS total,
                count(DISTINCT raw_service_name) FILTER (WHERE raw_service_name <> '[Без наименования]') AS distinct_services,
                count(*) FILTER (WHERE raw_service_name = '[Без наименования]') AS unnamed_lines,
                sum(line_total) AS net_amount,
                sum(line_total) FILTER (WHERE line_total > 0) AS positive_amount,
                coalesce(sum(line_total) FILTER (WHERE line_total < 0), 0) AS negative_amount,
                count(*) FILTER (WHERE line_total = 0) AS zero_lines,
                count(*) FILTER (WHERE line_total < 0) AS negative_lines,
                count(*) FILTER (WHERE round(qty * unit_price, 2) <> line_total) AS qty_price_diff,
                count(*) FILTER (WHERE qty <= 0) AS nonpositive_qty,
                count(*) FILTER (WHERE unit_price < 0) AS negative_price,
                count(*) FILTER (WHERE doctor_name IS NULL) AS missing_doctor
            FROM services_rendered"""
        )
        report["reconciliation"] = row(
            """SELECT count(*) AS mismatching_visits
            FROM visits v
            LEFT JOIN (
                SELECT visit_id, count(*) n, sum(line_total) a
                FROM services_rendered GROUP BY visit_id
            ) s USING (visit_id)
            WHERE v.services_count <> coalesce(s.n, 0) OR v.total_visit_sum IS DISTINCT FROM s.a"""
        )
        report["categories"] = records(
            """SELECT service_category AS category, count(*) AS lines,
                count(DISTINCT raw_service_name) AS distinct_names, sum(line_total) AS net_amount
            FROM services_rendered GROUP BY service_category ORDER BY sum(line_total) DESC"""
        )
        report["bronze"] = row(
            """SELECT count(*) AS cards,
                count(nullif(raw_author, '')) AS authors_present,
                count(nullif(raw_comment, '')) AS comments_present,
                count(nullif(raw_warehouse, '')) AS warehouse_present,
                count(nullif(raw_contractor, '')) AS contractor_present
            FROM visit_raw_private"""
        )
        report["empty_reasons"] = records(
            "SELECT empty_reason_code AS code, count(*) AS cards FROM visits WHERE services_count = 0 GROUP BY 1 ORDER BY 2 DESC"
        )
        report["stages"] = records(
            "SELECT service_subcategory AS stage, count(*) AS lines, sum(line_total) AS amount FROM services_rendered GROUP BY 1 ORDER BY 1"
        )
        report["safe_view"] = row(
            """SELECT count(*) AS lines, count(doctor_code) AS with_doctor_code,
                count(*) FILTER (WHERE doctor_code !~ '^D[0-9]+$') AS invalid_codes
            FROM services_analytics_safe_v"""
        )
        report["mart"] = row(
            """SELECT count(*) AS patients, sum(paid_visits) AS positive_visits,
                sum(empty_visits) AS empty_visits, count(churn_prob) AS risk_scores,
                count(value_at_risk_rub) AS var_scores
            FROM patient_analytics_mart"""
        )
        net = report["lines"]["net_amount"] or Decimal(0)
        other = sum((r["net_amount"] for r in report["categories"] if r["category"] == OTHER), Decimal(0))
        report["other_net_pct"] = round(100 * other / net, 4) if net > 0 else None
        report["other_line_pct"] = (
            round(100 * Decimal(sum(r["lines"] for r in report["categories"] if r["category"] == OTHER)) / report["lines"]["total"], 4)
            if report["lines"]["total"]
            else None
        )
        catalogue = records(
            """SELECT raw_service_name, service_category, line_count, quantity, amount, frequency_rank, amount_rank
            FROM service_catalog_private ORDER BY frequency_rank, amount_rank, raw_service_name COLLATE "C" """
        )
        with (out / "service_catalog.csv").open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Код в этой выгрузке", "Категория", "Безопасная подпись", "Строк", "Количество", "Сумма руб.", "Ранг по частоте", "Ранг по сумме"])
            for i, r in enumerate(catalogue, 1):
                w.writerow([
                    f"S{i:04}", r["service_category"], classify(r["raw_service_name"])[1],
                    r["line_count"], r["quantity"], r["amount"], r["frequency_rank"], r["amount_rank"],
                ])
        (out / "quality.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    export(ap.parse_args().out)
