"""Durable autonomous pipeline orchestrator (Analytics SQL/Python -> ML Hurdle/SHAP -> LLM Drafts)."""
import time
import uuid
from pathlib import Path

from .analytics.associations import refresh_associations
from .analytics.triggers import apply_triggers
from .db import ADVISORY_LOCK_PIPELINE, connect, ensure_import_schema
from .llm.generator import prefill_top_drafts
from .logger import event
from .ml.predict import fit_and_score_mart
from .paths import ANALYTICS_DIR, ML_ARTIFACTS_DIR
from .ml.train_hurdle import write_metrics


def run_analytics_and_ml(cur, batch_id, demo_models: Path | None = None, trained_bundle=None) -> dict:
    # 1. SQL Marts (LTV, RFM, 5 segments)
    t0 = time.monotonic()
    cur.execute((ANALYTICS_DIR / "marts.sql").read_text(encoding="utf-8"))
    event(cur, "analytics", batch_id, "marts_refreshed", int((time.monotonic() - t0) * 1000))

    # 2. 7 Clinical Triggers
    t1 = time.monotonic()
    trig_stats = apply_triggers(cur)
    event(cur, "analytics", batch_id, "triggers_applied", int((time.monotonic() - t1) * 1000), trig_stats["triggered"])

    # 3. Clinical Association Rules (Lift > 1.2)
    t2 = time.monotonic()
    rules = refresh_associations(cur)
    event(cur, "analytics", batch_id, "associations_refreshed", int((time.monotonic() - t2) * 1000), len(rules))

    # 4. ML Hurdle CatBoost + SHAP + Hybrid Priority Score
    event(cur, "ml", batch_id, "start")
    t3 = time.monotonic()
    ml_res = fit_and_score_mart(cur, demo_models, trained_bundle)
    ml_code = "scored" if ml_res["mode"] == "catboost_hurdle" else ("fallback_baseline" if ml_res["scored"] else "unavailable")
    event(cur, "ml", batch_id, ml_code, int((time.monotonic() - t3) * 1000), ml_res["scored"])

    # 5. Pre-generate top DRAFT messages (Human-in-the-loop: never auto-sent)
    drafts_new = prefill_top_drafts(cur, batch_id)
    return {
        "triggers": trig_stats,
        "associations_count": len(rules),
        "ml": ml_res,
        "new_drafts": drafts_new,
    }


def process_next() -> bool:
    """Claim and process the next pending pipeline job durably."""
    batch_id = None
    try:
        with connect() as db, db.cursor() as cur:
            if not cur.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_PIPELINE,)).fetchone()[0]:
                return False
            found = cur.execute(
                """SELECT batch_id, new_visits FROM pipeline_jobs
                WHERE finished_at IS NULL AND retry_after <= now()
                ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"""
            ).fetchone()
            if not found:
                return False
            batch_id, _new = found
            t_all = time.monotonic()
            report = run_analytics_and_ml(cur, batch_id)
            cur.execute(
                "UPDATE pipeline_jobs SET finished_at = now(), attempts = attempts + 1 WHERE batch_id = %s",
                (batch_id,),
            )
            event(cur, "pipeline", batch_id, "completed", int((time.monotonic() - t_all) * 1000))
            db.commit()
            if report["ml"]["mode"] == "catboost_hurdle":
                write_metrics(ML_ARTIFACTS_DIR, report["ml"]["metrics"])
        return True
    except Exception:
        if batch_id:
            with connect() as db, db.cursor() as cur:
                cur.execute(
                    "UPDATE pipeline_jobs SET attempts = attempts + 1, retry_after = now() + INTERVAL '30 seconds' "
                    "WHERE batch_id = %s",
                    (batch_id,),
                )
                event(cur, "pipeline", batch_id, "retry")
        raise


def recalculate_all_now(demo_models: Path | None = None, trained_bundle=None) -> dict:
    """Manual or CLI full refresh of Analytics + ML + Drafts."""
    batch_id = uuid.uuid4()
    with connect() as db, db.cursor() as cur:
        ensure_import_schema(cur)
        cur.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_PIPELINE,))
        res = run_analytics_and_ml(cur, batch_id, demo_models, trained_bundle)
        event(cur, "pipeline", batch_id, "completed")
        db.commit()
        if res["ml"]["mode"] == "catboost_hurdle":
            write_metrics(ML_ARTIFACTS_DIR, res["ml"]["metrics"])
    return {"batch_id": str(batch_id), **res}


if __name__ == "__main__":
    import json
    ran = False
    while process_next():
        ran = True
    if not ran:
        print(json.dumps(recalculate_all_now(), ensure_ascii=False, indent=2))
