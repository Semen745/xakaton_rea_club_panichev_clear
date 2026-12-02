"""Structured PII-free event logger (file rotation + ilfa.pipeline_events)."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import uuid

EVENTS = {
    "etl": {"batch_committed", "reclassified", "upload_queued"},
    "watcher": {"detected", "processed", "failed", "retry"},
    "analytics": {"marts_refreshed", "triggers_applied", "associations_refreshed"},
    "ml": {"start", "trained", "scored", "fallback_baseline", "unavailable"},
    "llm": {
        "local_model", "gigachat", "gigachat_fallback", "template", "cache_hit", "filter", "template_prefill",
        "gigachat_fallback_missing_key", "gigachat_fallback_authorization", "gigachat_fallback_certificate",
        "gigachat_fallback_timeout", "gigachat_fallback_connection", "gigachat_fallback_provider_http",
        "gigachat_fallback_provider_response", "gigachat_fallback_validation",
    },
    "pipeline": {"completed", "retry"},
    "moderation": {"approved", "sent"},
}


def get_file_logger() -> logging.Logger:
    log = logging.getLogger("ilfa.pipeline")
    if not log.handlers:
        folder = Path(os.getenv("ILFA_LOG_DIR", "logs"))
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            folder / "pipeline.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log


def event(cur, module: str, batch, code: str, duration: int = 0, metric=None):
    if module not in EVENTS or code not in EVENTS[module]:
        raise ValueError(f"UNKNOWN_EVENT:{module}.{code}")
    batch_id = uuid.UUID(str(batch)) if batch else None
    duration_ms = int(duration)
    metric_val = int(metric) if metric is not None else None
    log = get_file_logger()
    log.info(
        "%s | %s | %s | %d | %s",
        module,
        batch_id or "-",
        code,
        duration_ms,
        metric_val if metric_val is not None else "-",
    )
    if cur is not None:
        cur.execute(
            "INSERT INTO pipeline_events(module, batch_id, event, duration_ms, metric) "
            "VALUES (%s, %s, %s, %s, %s)",
            (module, batch_id, code, duration_ms, metric_val),
        )
