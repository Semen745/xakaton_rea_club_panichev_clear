"""Autonomous file upload & monitoring: POST /api/etl/upload and GET /api/etl/logs."""
from pathlib import Path, PureWindowsPath
import tempfile
from threading import Lock
import time
from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Response, UploadFile
from psycopg.rows import dict_row
from starlette.concurrency import run_in_threadpool

from ..db import ADVISORY_LOCK_WATCHER, connect
from ..etl.import_audit import mask_diagnostic_filename
from ..etl.etl import is_card, run as run_etl
from ..etl.import_audit import rejected
from ..etl.watcher import process_file
from ..logger import event
from ..orchestrator import process_next

router = APIRouter(prefix="/api/etl", tags=["etl"])
upload_pipeline_lock = Lock()


def finish_upload_jobs():
    with upload_pipeline_lock:
        while process_next():
            pass


@router.post("/upload")
async def upload_cards(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not name or name in (".", "..") or len(name) > 200:
        raise HTTPException(400, "Некорректное имя файла")

    content = await file.read(64 * 1024 * 1024 + 1)
    if len(content) > 64 * 1024 * 1024:
        raise HTTPException(413, "Файл превышает 64 МБ")

    result = await run_in_threadpool(process_upload, name, content)
    if result["pipeline_queued"]:
        background_tasks.add_task(finish_upload_jobs)
    return result


def process_upload(name: str, content: bytes):
    started = time.monotonic()
    if not is_card(Path(name)) and Path(name).suffix.lower() not in {".zip", ".rar"}:
        return report_batch(rejected("ui_upload", name, skipped=1), started)
    with tempfile.TemporaryDirectory() as scratch:
        raw_path = Path(scratch) / name
        raw_path.write_bytes(content)
        return report_batch(process_file(raw_path, "ui_upload"), started)


@router.post("/upload-folder")
def upload_folder(background_tasks: BackgroundTasks, files: list[UploadFile] = File(...)):
    started = time.monotonic()
    if len(files) > 200:
        raise HTTPException(413, "За один запрос можно передать до 200 карточек")
    size = 0
    skipped = 0
    with tempfile.TemporaryDirectory() as scratch:
        cards = Path(scratch)
        for upload in files:
            parts = (upload.filename or "").split("/")
            if any(not p or p in (".", "..") or p.endswith((" ", ".")) or len(p) > 200
                   or PureWindowsPath(p).is_reserved() or any(ord(c) < 32 or c in '<>:"\\|?*' for c in p)
                   for p in parts):
                raise HTTPException(400, "Некорректный путь карточки")
            path = cards.joinpath(*parts)
            if not is_card(path):
                skipped += 1
                continue
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as dest:
                    while chunk := upload.file.read(1024 * 1024):
                        size += len(chunk)
                        if size > 60 * 1024 * 1024:
                            raise HTTPException(413, "Партия превышает 60 МБ")
                        dest.write(chunk)
            except (FileExistsError, NotADirectoryError, IsADirectoryError):
                raise HTTPException(400, "Конфликт путей внутри папки") from None
        result = run_etl(cards, skipped_files=skipped)
    response = report_batch(result, started)
    if response["pipeline_queued"]:
        background_tasks.add_task(finish_upload_jobs)
    return response


def report_batch(etl_res, started):
    with connect() as db, db.cursor() as cur:
        queued = cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pipeline_jobs WHERE batch_id = %s AND finished_at IS NULL)",
            (etl_res["batch_id"],),
        ).fetchone()[0]
        event(cur, "etl", etl_res["batch_id"], "upload_queued", int((time.monotonic() - started) * 1000), etl_res["new_visits"])

    return {
        "batch_id": etl_res["batch_id"],
        "import_batch_id": etl_res["import_batch_id"],
        "skipped_files": etl_res["skipped_files"],
        "files_processed": etl_res["files"],
        "new_visits": etl_res["new_visits"],
        "statuses": etl_res["statuses"],
        "identity_review": etl_res["identity_review"],
        "recalculated_mart": False,
        "processing_mode": "queued" if queued else "complete",
        "pipeline_queued": queued,
        "elapsed_seconds": round(time.monotonic() - started, 2),
    }


@router.get("/import-batches")
def import_batches(response: Response):
    response.headers["Cache-Control"] = "no-store"
    with connect() as db, db.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""SELECT * FROM etl_import_batches ORDER BY batch_id DESC LIMIT 25""").fetchall()
    return {"items": rows}


@router.get("/import-batches/{batch_id}/errors")
def import_errors(batch_id: int, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with connect() as db, db.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""
            WITH ranked AS (
                SELECT error_code, error_message, COALESCE(inner_path, source_filename) AS filename,
                       row_number() OVER (PARTITION BY error_code ORDER BY id) AS position
                FROM etl_import_errors WHERE batch_id = %s
            )
            SELECT error_code, error_message, count(*) AS files,
                   array_agg(filename ORDER BY position) FILTER (WHERE position <= 10) AS examples
            FROM ranked GROUP BY error_code, error_message ORDER BY files DESC, error_code
        """, (batch_id,)).fetchall()
    for row in rows:
        row["examples"] = [mask_diagnostic_filename(name) for name in row["examples"] or []]
    return {"items": rows}


@router.get("/quality")
def data_quality():
    with connect() as db, db.cursor() as cur:
        total, empty, paid, free_with_services = cur.execute(
            """SELECT COUNT(*), COUNT(*) FILTER (WHERE services_count = 0),
                      COUNT(*) FILTER (WHERE services_count > 0 AND total_visit_sum > 0),
                      COUNT(*) FILTER (WHERE services_count > 0 AND COALESCE(total_visit_sum, 0) <= 0)
               FROM visits"""
        ).fetchone()
        reasons = cur.execute(
            """SELECT COALESCE(empty_reason_code, 'UNKNOWN_EMPTY'), COUNT(*)
               FROM visits WHERE services_count = 0 GROUP BY 1 ORDER BY 2 DESC, 1"""
        ).fetchall()
    return {"total_visits": total, "empty_visits": empty, "paid_visits": paid, "free_with_services": free_with_services,
            "reasons": [{"code": code, "cards": cards} for code, cards in reasons]}


@router.get("/logs")
def etl_logs():
    with connect() as db, db.cursor() as cur:
        batches = cur.execute(
            """SELECT
                batch_id::text,
                MIN(processed_at) AS started_at,
                COUNT(*)::int AS files,
                SUM(parsed_rows)::int AS parsed_rows,
                COUNT(*) FILTER (WHERE status = 'OK')::int AS ok_cnt,
                COUNT(*) FILTER (WHERE status = 'WARNING')::int AS warn_cnt,
                COUNT(*) FILTER (WHERE status = 'SKIPPED')::int AS skip_cnt,
                COUNT(*) FILTER (WHERE status = 'ERROR')::int AS err_cnt,
                COUNT(*) FILTER (WHERE status = 'ERROR' AND starts_with(error_reason, 'PATIENT_IDENTITY_'))::int AS identity_review
            FROM etl_audit_log
            GROUP BY batch_id
            ORDER BY MIN(processed_at) DESC
            LIMIT 25"""
        ).fetchall()

        events = cur.execute(
            """SELECT event_id, module, batch_id::text, event, duration_ms, metric, created_at
            FROM pipeline_events
            ORDER BY event_id DESC
            LIMIT 40"""
        ).fetchall()

        mart_ts = cur.execute("SELECT MAX(updated_at) FROM patient_analytics_mart").fetchone()[0]
        pending_jobs = cur.execute("SELECT COUNT(*)::int FROM pipeline_jobs WHERE finished_at IS NULL").fetchone()[0]
        watcher_alive = cur.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND objid = %s)",
            (ADVISORY_LOCK_WATCHER,),
        ).fetchone()[0]

    return {
        "watcher_status": "running" if watcher_alive else "standby",
        "pending_jobs": pending_jobs,
        "mart_updated_at": mart_ts,
        "batches": [
            {
                "batch_id": b[0], "started_at": b[1], "files": b[2], "parsed_rows": b[3],
                "ok": b[4], "warning": b[5], "skipped": b[6], "error": b[7], "identity_review": b[8],
            }
            for b in batches
        ],
        "recent_events": [
            {
                "event_id": e[0], "module": e[1], "batch_id": e[2], "event": e[3],
                "duration_ms": e[4], "metric": e[5], "created_at": e[6],
            }
            for e in events
        ],
    }
