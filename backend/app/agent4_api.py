from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agents.incident_detection.service import Agent4Service
from app.auth import current_identity, get_db, officer_identity
from app.models.grievance import Grievance


router = APIRouter(prefix="/agent4", tags=["agent4"])


class AnalyzeInput(BaseModel):
    complaint: str = Field(min_length=1, max_length=10_000)
    category_id: str | None = None
    category: str | None = None
    subcategory: str | None = None
    department: str | None = None
    location: str | None = None
    location_details: dict[str, Any] = Field(default_factory=dict)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    created_at: datetime | None = None


class AssociationInput(BaseModel):
    grievance_id: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=5, max_length=1000)


class RemoveAssociationInput(AssociationInput):
    pass


class IncidentStatusInput(BaseModel):
    status: str
    resolution: str | None = Field(default=None, max_length=5000)


def _service_error(exc: Exception) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise exc


@router.post("/analyze")
def analyze(payload: AnalyzeInput, officer_id: str = Depends(officer_identity), db: Session = Depends(get_db)):
    return Agent4Service(db).analyze(
        payload.complaint,
        category_id=payload.category_id,
        category=payload.category,
        subcategory=payload.subcategory,
        department=payload.department,
        location=payload.location,
        location_details=payload.location_details,
        latitude=payload.latitude,
        longitude=payload.longitude,
        created_at=payload.created_at,
    )


@router.get("/incidents")
def list_incidents(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return Agent4Service(db).list_incidents(limit=limit, offset=offset)


@router.get("/detections/summary")
def detection_summary(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    return Agent4Service(db).detection_summary()


@router.post("/detections/backfill")
def backfill_detections(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(25, ge=1, le=50),
):
    try:
        return Agent4Service(db).backfill_unprocessed_grievances(limit=limit)
    except ValueError as exc:
        _service_error(exc)


@router.get("/incidents/{incident_id}")
def incident_detail(
    incident_id: str,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    result = Agent4Service(db).get_incident_details(incident_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return result


@router.get("/grievances/{grievance_id}/incident")
def grievance_incident(
    grievance_id: str,
    identity=Depends(current_identity),
    db: Session = Depends(get_db),
):
    subject, role = identity
    query = db.query(Grievance).filter(Grievance.grievance_id == grievance_id)
    if role == "citizen":
        query = query.filter(Grievance.citizen_id == subject)
    grievance = query.first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    return Agent4Service(db).get_grievance_incident(grievance_id)


@router.post("/incidents/{incident_id}/associate")
def associate_grievance(
    incident_id: str,
    payload: AssociationInput,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    try:
        return Agent4Service(db).associate_grievance(
            incident_id,
            payload.grievance_id,
            officer_id,
            payload.reason,
        )
    except (LookupError, ValueError) as exc:
        _service_error(exc)


@router.post("/incidents/{incident_id}/remove-association")
def remove_association(
    incident_id: str,
    payload: RemoveAssociationInput,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    try:
        return Agent4Service(db).remove_association(
            incident_id,
            payload.grievance_id,
            officer_id,
            payload.reason,
        )
    except (LookupError, ValueError) as exc:
        _service_error(exc)


@router.patch("/incidents/{incident_id}/status")
def update_incident_status(
    incident_id: str,
    payload: IncidentStatusInput,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    try:
        return Agent4Service(db).update_incident_status(
            incident_id,
            payload.status,
            officer_id,
            payload.resolution,
        )
    except (LookupError, ValueError) as exc:
        _service_error(exc)


@router.get("/incidents/{incident_id}/notifications")
def incident_notifications(
    incident_id: str,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    details = Agent4Service(db).get_incident_details(incident_id)
    if details is None:
        raise HTTPException(status_code=404, detail="Incident not found.")
    from app.models.incident import NotificationOutbox, Incident

    incident = db.query(Incident).filter(Incident.incident_id == incident_id).first()
    rows = (
        db.query(NotificationOutbox)
        .filter(NotificationOutbox.incident_id == incident.id)
        .order_by(NotificationOutbox.created_at.desc())
        .all()
    )
    return {
        "incident_id": incident_id,
        "items": [
            {
                "grievance_id": row.grievance_id,
                "event_type": row.event_type,
                "delivery_status": row.status,
                "attempts": row.attempts,
                "last_error": row.last_error,
                "created_at": row.created_at.isoformat(),
                "available_at": row.available_at.isoformat() if row.available_at else None,
            }
            for row in rows
        ],
    }


@router.get("/notifications/my")
def my_notifications(
    identity=Depends(current_identity),
    db: Session = Depends(get_db),
    grievance_id: str | None = None,
    limit: int = Query(100, ge=1, le=200),
):
    subject, role = identity
    if role != "citizen":
        raise HTTPException(status_code=403, detail="Citizen access required.")
    return Agent4Service(db).list_citizen_notifications(subject, grievance_id, limit)


@router.post("/notifications/retry")
def retry_notifications(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
):
    return Agent4Service(db).retry_failed_notifications(limit=limit)


@router.post("/propagations/retry")
def retry_propagations(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
):
    return Agent4Service(db).process_pending_propagations(
        limit=limit,
        retry_failed=True,
    )


@router.post("/detections/retry")
def retry_detections(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
):
    return Agent4Service(db).retry_detections(limit=limit, manual=True)
