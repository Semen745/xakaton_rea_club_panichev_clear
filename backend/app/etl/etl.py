"""Transactional Medallion visit loader (Bronze visit_raw_private + Silver + audit log)."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import uuid

from psycopg.types.json import Jsonb

from ..db import ADVISORY_LOCK_ETL, connect, copy_rows, ensure_import_schema
from ..logger import event
from .classify import classify_subcategory
from .identity import IdentityReview, resolve_patient, update_patient
from .parser import parse_file
from .import_audit import diagnostic_path, write_batch

EXTENSIONS = {".xls", ".xlsx", ".html", ".htm"}


def is_card(path):
    return not path.name.startswith("~$") and path.suffix.lower() in EXTENSIONS


def run(source: Path, workers: int = 6, *, origin="ui_upload", archive_name=None, skipped_files=0) -> dict:
    started = time.monotonic()
    started_at = datetime.now(timezone.utc)
    source = Path(source)
    if source.is_dir():
        candidates = sorted(p for p in source.rglob("*") if p.is_file())
        files = [p for p in candidates if is_card(p)]
        skipped_files += len(candidates) - len(files)
    elif is_card(source):
        files = [source]
    else:
        files = []
        skipped_files += 1
    batch = uuid.uuid4()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(parse_file, files))
    counts = Counter()
    with connect() as db, db.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_ETL,))
        ensure_import_schema(cur)
        existing = dict(cur.execute("SELECT source_filename, source_sha256 FROM visits").fetchall())
        digests = set(existing.values())
        captured = {
            r[0] for r in cur.execute("SELECT source_sha256 FROM visits JOIN visit_raw_private USING(visit_id)")
        }
        logs, accepted, enrich, errors = [], [], [], []
        inputs = sorted(zip(files, results), key=lambda item: not (item[1].card and item[1].card["external_id"]))
        for path, result in inputs:
            rel = path.relative_to(source).as_posix() if source.is_dir() else path.name
            result.filename = rel
            err = result.error
            card = result.card
            rows = len(card["lines"]) if card else 0
            if result.filename in existing and existing[result.filename] != result.digest:
                status, reason = "ERROR", "FILENAME_CONTENT_CONFLICT"
            elif err:
                status, reason = "ERROR", err
            elif result.digest in digests:
                status, reason = "SKIPPED", "ALREADY_LOADED"
            else:
                try:
                    patient_id = resolve_patient(cur, card)
                except IdentityReview as error:
                    status, reason = "ERROR", str(error)
                else:
                    update_patient(cur, patient_id, card)
                    status = "WARNING" if card["flags"] else "OK"
                    reason = ",".join(sorted(card["flags"])) or None
                    accepted.append((result, patient_id))
                    existing[result.filename] = result.digest
                    digests.add(result.digest)
            counts[status] += 1
            if status == "ERROR":
                errors.append((*diagnostic_path(rel, archive_name), reason))
            if status != "ERROR" and result.digest not in captured:
                enrich.append(result)
                captured.add(result.digest)
            audit_key = hashlib.sha256(rel.encode("utf-8")).hexdigest()
            logs.append((batch, audit_key, result.digest or None, result.fmt or None, status, reason, rows))

        cur.execute(
            """CREATE TEMP TABLE st_visit (
                filename text, digest text, number text, dt date, patient_id bigint,
                amount numeric, reported numeric, n integer
            ) ON COMMIT DROP"""
        )
        cur.execute(
            """CREATE TEMP TABLE st_line (
                filename text, ix integer, name text, category text, doctor text, qty numeric,
                price numeric, amount numeric, subcategory text
            ) ON COMMIT DROP"""
        )

        def headers():
            for result, patient_id in accepted:
                c = result.card
                yield (
                    result.filename, result.digest, c["number"], c["date"], patient_id,
                    c["total"], c["reported"], len(c["lines"]),
                )

        copy_rows(cur, "st_visit", headers())
        copy_rows(
            cur,
            "st_line",
            ((r.filename, *line, classify_subcategory(line[1], line[2])) for r, _ in accepted for line in r.card["lines"]),
        )
        cur.execute(
            """INSERT INTO visits(source_filename, source_sha256, source_visit_no, visit_date, patient_id,
                               total_visit_sum, reported_total, services_count)
            SELECT s.filename, s.digest, s.number, s.dt, s.patient_id, s.amount, s.reported, s.n
            FROM st_visit s ORDER BY s.filename"""
        )
        cur.execute(
            """INSERT INTO services_rendered(visit_id, patient_id, visit_date, source_row, raw_service_name,
                                          service_category, doctor_name, qty, unit_price, line_total, service_subcategory)
            SELECT v.visit_id, v.patient_id, v.visit_date, s.ix, s.name, s.category, s.doctor,
                   s.qty, s.price, s.amount, s.subcategory
            FROM st_line s JOIN visits v ON v.source_filename = s.filename"""
        )
        cur.execute(
            """CREATE TEMP TABLE st_raw (
                digest text, warehouse text, contractor text,
                author text, comment text, header jsonb, reason text
            ) ON COMMIT DROP"""
        )

        def raw_rows():
            for result in enrich:
                c = result.card
                raw = c["raw"]
                yield (
                    result.digest, raw["warehouse"], raw["contractor"],
                    raw["author"], raw["comment"],
                    Jsonb(raw["header"], dumps=lambda x: json.dumps(x, default=str)),
                    c["empty_reason"],
                )

        copy_rows(cur, "st_raw", raw_rows())
        cur.execute(
            """INSERT INTO visit_raw_private(visit_id, raw_warehouse, raw_contractor, raw_author, raw_comment, raw_header_json)
            SELECT v.visit_id, r.warehouse, r.contractor, r.author, r.comment, r.header
            FROM st_raw r JOIN visits v ON v.source_sha256 = r.digest
            ON CONFLICT (visit_id) DO NOTHING"""
        )
        cur.execute(
            """INSERT INTO authors_private(author_name)
            SELECT DISTINCT author FROM st_raw
            WHERE nullif(trim(author), '') IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM authors_private a WHERE a.author_name = st_raw.author)
            ORDER BY author"""
        )
        cur.execute(
            """UPDATE visits v
            SET author_code = a.author_code, empty_reason_code = r.reason
            FROM st_raw r
            LEFT JOIN authors_private a ON a.author_name = r.author
            WHERE v.source_sha256 = r.digest"""
        )
        cur.execute(
            """INSERT INTO doctors(doctor_name)
            SELECT DISTINCT doctor_name FROM services_rendered s
            WHERE doctor_name IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM doctors d WHERE d.doctor_name = s.doctor_name)
            ORDER BY doctor_name"""
        )
        if accepted or enrich:
            cur.execute("INSERT INTO pipeline_jobs(batch_id, new_visits) VALUES (%s, %s)", (batch, len(accepted)))
        copy_rows(
            cur,
            "etl_audit_log(batch_id, filename, source_sha256, file_format, status, error_reason, parsed_rows)",
            logs,
        )
        diagnostic_id = write_batch(cur, batch, origin, started_at, started, len(accepted),
                                    counts.get("SKIPPED", 0), skipped_files, errors)
        event(cur, "etl", batch, "batch_committed", int((time.monotonic() - started) * 1000), len(accepted))
    return {
        "batch_id": str(batch),
        "files": len(files) + skipped_files,
        "import_batch_id": diagnostic_id,
        "skipped_files": skipped_files,
        "statuses": dict(counts),
        "new_visits": len(accepted),
        "identity_review": sum(
            status == "ERROR" and bool(reason and reason.startswith("PATIENT_IDENTITY_"))
            for _, _, _, _, status, reason, _ in logs
        ),
        "elapsed_seconds": round(time.monotonic() - started, 2),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path, help="One extracted card or a directory tree")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    try:
        res = run(args.source, args.workers)
    except Exception as exc:
        raise SystemExit("BATCH_FAILED: " + type(exc).__name__) from None
    print(json.dumps(res, ensure_ascii=False))
    raise SystemExit(2 if res["statuses"].get("ERROR") else 0)
