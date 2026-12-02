"""Transaction-local sources for read-only analytics and queue queries."""

_TEST_IDENTITY = "COALESCE(identity_source, '') IN ('telegram-link-test', 'manual-demo')"


ACTIVE_PATIENTS_SQL = f"""SELECT * FROM ilfa.patients
    WHERE NOT ({_TEST_IDENTITY}) AND (NOT is_demo OR %s)"""


def source_status(cur):
    real, demo, test = cur.execute(
        f"""SELECT COALESCE(bool_or(NOT is_demo AND NOT ({_TEST_IDENTITY})), false),
                   COALESCE(bool_or(is_demo AND NOT ({_TEST_IDENTITY})), false),
                   COALESCE(bool_or({_TEST_IDENTITY}), false)
            FROM ilfa.patients"""
    ).fetchone()
    mode = "real" if real else "demo" if demo else "empty"
    return mode, real and demo, test


def apply_active_data_scope(cur):
    mode, mixed, test = source_status(cur)
    if mixed or test:
        cur.execute(
            f"CREATE TEMP TABLE patients ON COMMIT DROP AS {ACTIVE_PATIENTS_SQL}",
            (mode != "real",),
        )
        cur.execute("CREATE UNIQUE INDEX ON pg_temp.patients (patient_id)")
        for table in ("visits", "services_rendered", "patient_analytics_mart"):
            cur.execute(f"""CREATE TEMP TABLE {table} ON COMMIT DROP AS
                SELECT source.* FROM ilfa.{table} source JOIN pg_temp.patients USING (patient_id)""")
            cur.execute(f"CREATE INDEX ON pg_temp.{table} (patient_id)")
    return mode, mixed, mixed or test
