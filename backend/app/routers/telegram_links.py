from fastapi import APIRouter, Depends, HTTPException

from ..db import connect
from ..messaging.router import telegram_test_build
from .omnichannel import admin

router = APIRouter(prefix="/api", dependencies=[Depends(admin)])


@router.get("/patients/{patient_id}/telegram")
def telegram_status(patient_id: int):
    with connect() as db:
        row = db.execute("""SELECT COALESCE(c.telegram_status,'NOT_LINKED')
            FROM patients p LEFT JOIN patient_contacts_private c USING(patient_id)
            WHERE p.patient_id=%s AND (NOT p.is_demo OR %s)""", (patient_id, telegram_test_build())).fetchone()
    if not row:
        raise HTTPException(404, "PATIENT")
    return {"status": row[0]}
