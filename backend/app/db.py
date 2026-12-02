"""PostgreSQL 17 connection helper (schema ilfa, PGHOST-ready for Docker and local)."""
import os
import psycopg
from .paths import SQL_DIR

ADVISORY_LOCK_ETL = 496217231
ADVISORY_LOCK_PIPELINE = 496217232
ADVISORY_LOCK_WATCHER = 496217233
ADVISORY_LOCK_DRAFT = 496217234
TELEGRAM_MIGRATION = SQL_DIR / "migrations" / "003_telegram_bot_integration.sql"
COMMUNICATION_REVISIONS_MIGRATION = SQL_DIR / "migrations" / "004_communication_revisions.sql"


def connect():
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        return psycopg.connect(dsn, connect_timeout=8, options="-c search_path=ilfa,pg_catalog")
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        dbname=os.getenv("PGDATABASE", "ilfa"),
        user=os.getenv("PGUSER", "postgres"),
        port=int(os.getenv("PGPORT", "5432")),
        password=os.getenv("PGPASSWORD"),
        connect_timeout=8,
        options="-c search_path=ilfa,pg_catalog",
    )


def copy_rows(cur, table: str, rows):
    with cur.copy("COPY " + table + " FROM STDIN") as stream:
        for row in rows:
            stream.write_row(row)


def ensure_schema(cur):
    cur.execute((SQL_DIR / "schema.sql").read_text(encoding="utf-8"))
    cur.execute(TELEGRAM_MIGRATION.read_text(encoding="utf-8"))


def ensure_import_schema(cur):
    ready = """
        SELECT to_regclass('ilfa.etl_import_errors') IS NOT NULL,
               to_regclass('ilfa.telegram_consent_log') IS NOT NULL,
               to_regclass('ilfa.comm_cache_revision_uidx') IS NOT NULL
    """
    if all(cur.execute(ready).fetchone()):
        return
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_ETL,))
    import_ready, telegram_ready, revisions_ready = cur.execute(ready).fetchone()
    if not import_ready:
        ensure_schema(cur)
        return
    if not telegram_ready:
        cur.execute(TELEGRAM_MIGRATION.read_text(encoding="utf-8"))
    if not revisions_ready:
        cur.execute(COMMUNICATION_REVISIONS_MIGRATION.read_text(encoding="utf-8"))
