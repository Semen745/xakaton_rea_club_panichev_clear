"""Model quality metadata tied to the database's current data source."""
from datetime import datetime, timezone
import json

from ..analytics.scope import ACTIVE_PATIENTS_SQL, source_status
from ..paths import ML_ARTIFACTS_DIR

METRIC_KEYS = {
    "roc_auc": "catboost_roc_auc", "brier": "catboost_brier_score", "ece": "catboost_ece",
}


def source_mode(cur):
    return source_status(cur)[0]


def use_real_history(cur):
    """Shadow feature sources for this transaction when demo and real visits coexist."""
    mode, mixed, test = source_status(cur)
    if mixed or test:
        for table in ("visits", "services_rendered"):
            cur.execute(f"""CREATE TEMP TABLE {table} ON COMMIT DROP AS
                SELECT source.* FROM ilfa.{table} source
                JOIN ({ACTIVE_PATIENTS_SQL}) p USING (patient_id)""", (mode != "real",))
            cur.execute(f"CREATE INDEX ON pg_temp.{table} (visit_date)")
    return mixed or test


def normalized_source(value):
    return {"postgresql": "real", "synthetic": "demo"}.get(value, value)


def horizon_quality(metrics):
    quality = {}
    for days in ("30", "90", "180"):
        report = (metrics.get("horizons") or {}).get(days, {})
        values = metrics if days == "90" else report.get("published") or report.get("raw") or {}
        quality[days] = {label: values.get(field) for label, field in METRIC_KEYS.items()}
    return quality


def publish_metadata(metrics, data_source, patients, visits):
    return {
        **metrics, "data_source": data_source, "trained_at": metrics.get("trained_at") or datetime.now(timezone.utc).isoformat(),
        "archive_patients": patients, "archive_visits": visits, "quality_by_horizon": horizon_quality(metrics),
    }


def current_metrics(cur):
    mode = source_mode(cur)
    try:
        metrics = json.loads((ML_ARTIFACTS_DIR / "metrics.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metrics = None
    if not isinstance(metrics, dict) or mode == "empty" or normalized_source(metrics.get("data_source")) != mode:
        metrics = None
    if metrics is not None:
        metrics = {**metrics, "data_source": mode, "quality_by_horizon": horizon_quality(metrics)}
    return {"data_source": mode, "is_demo_mode": mode == "demo", "metrics": metrics}
