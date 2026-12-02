"""LLM draft generation & moderation: POST /api/patients/{id}/draft and PATCH /api/messages/{id}."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..db import connect
from ..llm.generator import ensure_patient_draft, moderate_message

router = APIRouter(prefix="/api", tags=["messages"])


class DraftRequest(BaseModel):
    tone: str | None = None
    force: bool = False
    manual: bool = False
    source_message_id: int | None = Field(default=None, gt=0)


class MessagePatch(BaseModel):
    body_text: str | None = Field(default=None, max_length=600)
    status: str | None = Field(default=None, pattern="^(DRAFT|APPROVED|SENT)$")


@router.post("/patients/{patient_id}/draft")
def create_or_get_draft(patient_id: int, req: DraftRequest):
    with connect() as db, db.cursor() as cur:
        res = ensure_patient_draft(
            cur, patient_id, tone_override=req.tone, force=req.force,
            manual=req.manual or req.source_message_id is not None, source_message_id=req.source_message_id,
        )
    if not res:
        raise HTTPException(status_code=404, detail="Patient not found")
    return res


@router.patch("/messages/{msg_id}")
def update_message(msg_id: int, patch: MessagePatch):
    if patch.status=='SENT':
        raise HTTPException(409,'USE_DELIVERY_CONFIRMATION')
    try:
        with connect() as db, db.cursor() as cur:
            res = moderate_message(cur, msg_id, new_status=patch.status, body_text=patch.body_text)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if not res:
        raise HTTPException(status_code=404, detail="Message not found")
    return res
