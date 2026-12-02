"""Structured, bounded import diagnostics without storing copies of failed files."""
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import PurePosixPath
import time
from uuid import uuid4

from ..db import connect, copy_rows, ensure_import_schema

ERRORS = {
    "PARSE_ERROR": "Не удалось прочитать карточку визита.",
    "EMPTY_FILE": "Файл пуст.",
    "INVALID_DATE": "Укажите корректную дату визита.",
    "MISSING_VISIT_DATE": "Укажите дату визита.",
    "MISSING_PATIENT": "В карточке отсутствует ФИО пациента.",
    "UNSUPPORTED_FORMAT": "Формат файла не поддерживается.",
    "INVALID_ARCHIVE": "Не удалось прочитать архив.",
    "ARCHIVE_LIMIT": "Превышен допустимый размер или состав архива.",
    "EMPTY_ARCHIVE": "В архиве отсутствуют карточки визитов.",
    "UNEXPECTED_MEMBER": "В архиве указан недопустимый путь.",
    "FILENAME_CONTENT_CONFLICT": "Файл с этим именем уже загружен с другим содержимым.",
}


def write_batch(cur, batch, source, started_at, started, new, duplicates, skipped, errors):
    diagnostic_id = cur.execute("""
        INSERT INTO etl_import_batches
            (pipeline_batch_id, source, started_at, finished_at, new_visits, duplicates, error_count, skipped_files, duration_sec)
        VALUES (%s,%s,%s,clock_timestamp(),%s,%s,%s,%s,%s) RETURNING batch_id
    """, (batch, source, started_at, new, duplicates, len(errors), skipped, round(time.monotonic() - started, 2))).fetchone()[0]
    copy_rows(cur, "etl_import_errors(batch_id, source_filename, inner_path, error_code, error_message)", (
        (diagnostic_id, filename[:250], inner[:500] if inner else None, code, ERRORS.get(code, ERRORS["PARSE_ERROR"]))
        for filename, inner, code in errors
    ))
    return diagnostic_id


def rejected(source, filename, code=None, skipped=0):
    batch = uuid4()
    with connect() as db, db.cursor() as cur:
        ensure_import_schema(cur)
        diagnostic_id = write_batch(cur, batch, source, datetime.now(timezone.utc), time.monotonic(),
                                    0, 0, skipped, [(filename, None, code)] if code else [])
    return {"batch_id": str(batch), "import_batch_id": diagnostic_id, "statuses": {"ERROR": 1} if code else {},
            "new_visits": 0, "identity_review": 0, "skipped_files": skipped, "files": skipped or 1,
            "elapsed_seconds": 0}


def mask_diagnostic_filename(filename):
    if not filename or os.getenv("ETL_MASK_ERROR_FILENAMES", "false").strip().lower() != "true":
        return filename
    extension = PurePosixPath(filename).suffix.lower()
    if extension not in {".xls", ".xlsx", ".zip", ".rar", ".htm", ".html"}:
        extension = ""
    digest = sha256(filename.encode("utf-8")).hexdigest()[:12]
    return f"file_{digest}{extension}"


def diagnostic_path(relative, archive):
    if archive:
        return archive, relative
    name = PurePosixPath(relative).name
    return name, relative if relative != name else None
