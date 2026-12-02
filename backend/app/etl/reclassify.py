"""Re-apply classify.py categories and clinical stages to existing rows in one transaction."""
import json
import time
import uuid

from ..db import ADVISORY_LOCK_ETL, connect, copy_rows
from ..logger import event
from .classify import classify, classify_subcategory


def run() -> dict:
    started = time.monotonic()
    with connect() as db, db.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_ETL,))
        names = [r[0] for r in cur.execute("SELECT DISTINCT raw_service_name FROM services_rendered")]
        cur.execute("CREATE TEMP TABLE mapping(name text PRIMARY KEY, category text, stage text) ON COMMIT DROP")
        mapping = []
        for name in names:
            category = classify(name)[0]
            mapping.append((name, category, classify_subcategory(name, category)))
        copy_rows(cur, "mapping", mapping)
        cur.execute(
            """UPDATE services_rendered s
            SET service_category = m.category, service_subcategory = m.stage
            FROM mapping m
            WHERE s.raw_service_name = m.name
              AND (s.service_category, s.service_subcategory) IS DISTINCT FROM (m.category, m.stage)"""
        )
        changed = cur.rowcount
        batch = uuid.uuid4()
        if changed:
            cur.execute("INSERT INTO pipeline_jobs(batch_id, new_visits) VALUES (%s, 0)", (batch,))
        event(cur, "etl", batch, "reclassified", int((time.monotonic() - started) * 1000), changed)
    return {"names": len(names), "updated_lines": changed}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
