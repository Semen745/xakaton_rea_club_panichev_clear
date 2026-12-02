"""Calendar-month management report, bounded by the dates present in the clinic data."""
from calendar import monthrange
from datetime import date, timedelta

LATEST_STATUS = """(SELECT c.status FROM communications_cache c WHERE c.patient_id = m.patient_id
                    ORDER BY c.updated_at DESC, c.msg_id DESC LIMIT 1)"""


def report(cur, month):
    first, last = cur.execute("SELECT MIN(visit_date), MAX(visit_date) FROM visits").fetchone()
    pending = cur.execute(f"SELECT COUNT(*) FROM patient_analytics_mart m WHERE {LATEST_STATUS} = 'DRAFT'").fetchone()[0]
    updated = cur.execute("SELECT MAX(updated_at) FROM patient_analytics_mart").fetchone()[0]
    errors = cur.execute("""SELECT COUNT(*) FROM etl_audit_log WHERE status='ERROR' AND batch_id=(
        SELECT batch_id FROM etl_audit_log ORDER BY processed_at DESC LIMIT 1)""").fetchone()[0]
    demo = cur.execute("SELECT bool_and(is_demo) FROM patients").fetchone()[0]
    result = dict(demo=bool(demo), first=first, last=last, updated=updated, drafts=pending, errors=errors, period=None)
    if not last:
        return result
    start = date.fromisoformat(month + "-01") if month else last.replace(day=1)
    finish = start.replace(day=monthrange(start.year, start.month)[1])
    if start > last or finish < first:
        return result
    end = min(finish, last)
    start = max(start, first)
    prev_last = start.replace(day=1) - timedelta(days=1)
    prev_start = prev_last.replace(day=min(start.day, prev_last.day))
    prev_end = prev_last if end == finish else prev_last.replace(day=min(end.day, prev_last.day))
    def stats(a, b):
        return cur.execute("""SELECT COALESCE(SUM(total_visit_sum),0)::float,
            COUNT(DISTINCT patient_id) FROM visits WHERE total_visit_sum>0 AND visit_date BETWEEN %s AND %s""",
            (a,b)).fetchone()
    def series(a,b):
        return dict(cur.execute("""SELECT EXTRACT(DAY FROM visit_date)::int, SUM(GREATEST(total_visit_sum,0))::float
            FROM visits WHERE visit_date BETWEEN %s AND %s GROUP BY 1""",(a,b)).fetchall())
    comparable = prev_start >= first and (start.day == prev_start.day)
    cats = cur.execute("""SELECT COALESCE(service_category,'Прочее'), SUM(line_total)::float
        FROM services_rendered WHERE visit_date BETWEEN %s AND %s GROUP BY 1 HAVING SUM(line_total)>0
        ORDER BY 2 DESC,1""",(start,end)).fetchall()
    doctors = cur.execute("""SELECT COALESCE(d.doctor_code, 'Без врача'), SUM(s.line_total)::float
        FROM services_rendered s LEFT JOIN doctors d ON d.doctor_name=s.doctor_name
        WHERE s.visit_date BETWEEN %s AND %s GROUP BY 1 HAVING SUM(s.line_total)>0 ORDER BY 2 DESC,1""",
        (start,end)).fetchall()
    segments = cur.execute("""SELECT COALESCE(m.business_segment,'Без сегмента'),COUNT(DISTINCT v.patient_id)
        FROM visits v LEFT JOIN patient_analytics_mart m USING(patient_id)
        WHERE v.visit_date BETWEEN %s AND %s AND v.total_visit_sum>0 GROUP BY 1 ORDER BY 2 DESC,1""",
        (start,end)).fetchall()
    result['period'] = dict(doctors=doctors, segments=segments,start=start,end=end,previous_start=prev_start,previous_end=prev_end,
        current=stats(start,end), previous=stats(prev_start,prev_end) if comparable else None,
        daily=series(start,end), prior_daily=series(prev_start,prev_end) if comparable else None,categories=cats)
    return result
