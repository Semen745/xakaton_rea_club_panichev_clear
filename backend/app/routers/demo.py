"""Fictional patient preview and appointment requests."""
from fastapi import APIRouter, HTTPException

from ..db import connect
from ..llm.generator import render_local_name
from ..messaging.renderer import with_booking, DEFAULT_BOOKING_URL

router = APIRouter(prefix="/api/demo", tags=["demo"])


def require_demo_patient(cur, patient_id: int):
    row = cur.execute(
        "SELECT first_name FROM demo_patients WHERE patient_id = %s", (patient_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Demo patient not found")
    return row[0]


@router.get("/patients/{patient_id}")
def demo_patient(patient_id: int):
    with connect() as db, db.cursor() as cur:
        first_name = require_demo_patient(cur, patient_id)
        visits = cur.execute(
            """SELECT v.visit_date, array_agg(DISTINCT s.service_category ORDER BY s.service_category)
            FROM visits v JOIN services_rendered s USING (visit_id)
            WHERE v.patient_id = %s AND v.source_filename LIKE 'demo-visit-%%'
            GROUP BY v.visit_id, v.visit_date
            ORDER BY v.visit_date DESC, v.visit_id DESC LIMIT 5""",
            (patient_id,),
        ).fetchall()
        approved = cur.execute(
            """SELECT COALESCE(demo_approved_text, final_text, generated_text_masked)
            FROM communications_cache
            WHERE patient_id = %s
              AND (demo_approved_at IS NOT NULL OR status IN ('APPROVED', 'SENT'))
            ORDER BY COALESCE(demo_approved_at, updated_at) DESC, msg_id DESC LIMIT 1""",
            (patient_id,),
        ).fetchone()
        request = cur.execute(
            "SELECT requested_at FROM demo_appointment_requests WHERE patient_id = %s",
            (patient_id,),
        ).fetchone()
        links = cur.execute(
            "SELECT booking_url, telegram_channel_url FROM clinic_settings WHERE singleton"
        ).fetchone()
    return {
        "first_name": first_name,
        "reminder": with_booking(render_local_name(approved[0], first_name), (links[0] if links else None) or DEFAULT_BOOKING_URL, truncate=True) if approved else None,
        "visits": [{"visit_date": when, "categories": categories} for when, categories in visits],
        "appointment_requested_at": request[0] if request else None,
        **({"booking_url": links[0]} if links and links[0] else {}),
        **({"telegram_channel_url": links[1]} if links and links[1] else {}),
    }


@router.post("/patients/{patient_id}/appointments")
def request_appointment(patient_id: int):
    with connect() as db, db.cursor() as cur:
        require_demo_patient(cur, patient_id)
        cur.execute(
            """INSERT INTO demo_appointment_requests (patient_id) VALUES (%s)
            ON CONFLICT (patient_id) DO NOTHING""",
            (patient_id,),
        )
        requested_at = cur.execute(
            "SELECT requested_at FROM demo_appointment_requests WHERE patient_id = %s",
            (patient_id,),
        ).fetchone()[0]
    return {"requested_at": requested_at}


@router.get("/appointments")
def appointment_requests():
    with connect() as db, db.cursor() as cur:
        rows = cur.execute(
            """SELECT patient_id, p.first_name, r.requested_at
            FROM demo_appointment_requests r JOIN demo_patients p USING (patient_id)
            ORDER BY r.requested_at DESC, patient_id""",
        ).fetchall()
    return {"items": [
        {"patient_id": patient_id, "first_name": name, "requested_at": when}
        for patient_id, name, when in rows
    ]}
