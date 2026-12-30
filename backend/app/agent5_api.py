import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.predictive.service import Agent5Service, PredictionUnavailableError
from app.auth import get_db, officer_identity
from app.models.auth import Officer
from app.models.grievance import Grievance

router = APIRouter(prefix="/agent5", tags=["agent5"])
LOGGER = logging.getLogger(__name__)


class AcknowledgeInput(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


def _department_scope(officer_id: str, db: Session) -> str | None:
    officer = db.get(Officer, officer_id)
    if officer is None:
        raise HTTPException(status_code=401, detail="Officer account is unavailable.")
    role = (officer.role or "").casefold()
    if role == "admin":
        return None
    if not officer.department:
        raise HTTPException(
            status_code=403,
            detail="A department assignment is required to access predictive operations data.",
        )
    return officer.department


def _ensure_grievance_scope(
    grievance_id: str, department: str | None, db: Session
) -> None:
    query = db.query(Grievance).filter(Grievance.grievance_id == grievance_id)
    if department is not None:
        query = query.filter(Grievance.department == department)
    if query.first() is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")


def _service_error(exc: Exception) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, PredictionUnavailableError):
        raise HTTPException(
            status_code=503, detail="Predictive analysis is temporarily unavailable."
        ) from exc
    if isinstance(exc, (ValueError, FileNotFoundError, SQLAlchemyError)):
        LOGGER.warning("Agent 5 request unavailable (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Predictive analysis is temporarily unavailable."
        ) from exc
    raise exc


@router.get("/monitor")
def monitor_dashboard(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).monitor_dashboard(department)
    except (ValueError, FileNotFoundError, SQLAlchemyError) as exc:
        _service_error(exc)


@router.post("/monitor/run")
def run_monitoring(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).run_monitoring(department)
    except (ValueError, FileNotFoundError, SQLAlchemyError) as exc:
        _service_error(exc)


@router.post("/analyze/{grievance_id}")
def analyze_grievance(
    grievance_id: str,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    _ensure_grievance_scope(grievance_id, department, db)
    try:
        return Agent5Service(db).predict_grievance(grievance_id)
    except (
        LookupError,
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)


@router.get("/predictions")
def list_predictions(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).list_predictions(department, limit)
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)


@router.get("/predictions/{grievance_id}")
def get_prediction(
    grievance_id: str,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    _ensure_grievance_scope(grievance_id, department, db)
    try:
        result = Agent5Service(db).get_prediction(grievance_id, department)
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)
    if result is None:
        raise HTTPException(status_code=404, detail="No prediction is available yet.")
    return result


@router.get("/recurrence")
def recurrence(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    window_days: int = Query(90, ge=7, le=365),
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).recurrence_insights(department, window_days)
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)


@router.get("/department-insights")
def department_insights(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).department_insights(department)
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)


@router.get("/escalations")
def escalations(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    limit: int = Query(100, ge=1, le=500),
    unacknowledged_only: bool = False,
):
    department = _department_scope(officer_id, db)
    try:
        return Agent5Service(db).list_alerts(
            department=department,
            limit=limit,
            unacknowledged_only=unacknowledged_only,
        )
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)


@router.get("/escalations/{alert_id}")
def escalation_detail(
    alert_id: str,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    department = _department_scope(officer_id, db)
    try:
        result = Agent5Service(db).alert_details(alert_id, department)
    except (
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)
    if result is None:
        raise HTTPException(status_code=404, detail="Escalation alert not found.")
    return result


@router.post("/escalations/{alert_id}/acknowledge")
def acknowledge_escalation(
    alert_id: str,
    payload: AcknowledgeInput,
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
):
    try:
        _department_scope(officer_id, db)
        return Agent5Service(db).acknowledge_alert(alert_id, officer_id, payload.note)
    except (
        LookupError,
        PermissionError,
        ValueError,
        FileNotFoundError,
        SQLAlchemyError,
        PredictionUnavailableError,
    ) as exc:
        _service_error(exc)
