from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.case_memory.service import CaseMemoryService
from app.auth import current_identity, get_db
from app.models.grievance import Grievance


router = APIRouter(prefix="/agent3", tags=["agent3"])


class RetrieveInput(BaseModel):
    complaint: str
    top_k: int = 5


def _officer(identity: tuple[str, str]) -> None:
    subject, role = identity
    if role != "officer":
        raise HTTPException(status_code=403, detail="Officer access required.")


@router.post("/retrieve")
def retrieve(payload: RetrieveInput, identity=Depends(current_identity), db: Session = Depends(get_db)):
    _officer(identity)
    return CaseMemoryService(db).retrieve(payload.complaint, payload.top_k)


@router.get("/evidence/{grievance_id}")
def evidence(grievance_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    _officer(identity)
    grievance = db.query(Grievance).filter(Grievance.grievance_id == grievance_id).first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    result = CaseMemoryService(db).retrieve(grievance.original_complaint, top_k=5)
    return {
        "grievance_id": grievance_id,
        "original_complaint": grievance.original_complaint,
        "case_memory": result,
    }
