import os
import re
import logging
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.agents.intake.agent import ConversationalIntakeAgent
from app.agents.incident_detection.service import Agent4Service
from app.auth import (
    citizen_identity,
    create_token,
    get_db,
    hash_password,
    current_identity,
    officer_identity,
    verify_password,
)
from app.models.auth import Citizen, Officer
from app.models.grievance import AgentDecision, Attachment, Grievance


router = APIRouter()
LOGGER = logging.getLogger(__name__)


class RegisterInput(BaseModel):
    name: str
    email: str
    phone: str | None = None
    password: str


class LoginInput(BaseModel):
    email: str
    password: str


class OfficerBootstrap(BaseModel):
    bootstrap_key: str
    email: str
    password: str
    name: str
    department: str | None = None


class StatusInput(BaseModel):
    status: str
    note: str | None = None


def _email(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    return value


def _password(value: str) -> None:
    if len(value) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")


@router.post("/auth/register")
def register(payload: RegisterInput, db: Session = Depends(get_db)):
    email = _email(payload.email)
    _password(payload.password)
    if db.query(Citizen).filter(Citizen.email == email).first():
        raise HTTPException(status_code=409, detail="An account already exists for this email.")
    citizen = Citizen(name=payload.name.strip(), email=email, phone=payload.phone, password_hash=hash_password(payload.password))
    db.add(citizen)
    db.commit()
    db.refresh(citizen)
    return {"token": create_token(citizen.id, "citizen"), "role": "citizen", "name": citizen.name, "id": citizen.id}


@router.post("/auth/login")
def citizen_login(payload: LoginInput, db: Session = Depends(get_db)):
    citizen = db.query(Citizen).filter(Citizen.email == _email(payload.email)).first()
    if citizen is None or not verify_password(payload.password, citizen.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    return {"token": create_token(citizen.id, "citizen"), "role": "citizen", "name": citizen.name, "id": citizen.id}


@router.post("/auth/officer/login")
def officer_login(payload: LoginInput, db: Session = Depends(get_db)):
    officer = db.query(Officer).filter(Officer.email == _email(payload.email)).first()
    if officer is None or not verify_password(payload.password, officer.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    return {"token": create_token(officer.id, "officer"), "role": "officer", "name": officer.name, "id": officer.id, "department": officer.department}


@router.post("/auth/officer/bootstrap")
def officer_bootstrap(payload: OfficerBootstrap, db: Session = Depends(get_db)):
    expected = os.getenv("OFFICER_BOOTSTRAP_KEY")
    if not expected or payload.bootstrap_key != expected:
        raise HTTPException(status_code=403, detail="Officer bootstrap is not enabled.")
    email = _email(payload.email)
    _password(payload.password)
    if db.query(Officer).filter(Officer.email == email).first():
        raise HTTPException(status_code=409, detail="Officer account already exists.")
    officer = Officer(name=payload.name.strip(), email=email, password_hash=hash_password(payload.password), department=payload.department)
    db.add(officer)
    db.commit()
    db.refresh(officer)
    return {"message": "Officer account created.", "id": officer.id}


@router.get("/auth/me")
def me(identity=Depends(current_identity)):
    subject, role = identity
    return {"id": subject, "role": role}


@router.get("/grievances/my")
def my_grievances(citizen_id: str = Depends(citizen_identity), db: Session = Depends(get_db)):
    rows = db.query(Grievance).filter(Grievance.citizen_id == citizen_id).order_by(Grievance.created_at.desc()).all()
    return [_serialize(row, db) for row in rows]


@router.get("/grievances")
def list_grievances(
    officer_id: str = Depends(officer_identity),
    db: Session = Depends(get_db),
    search: str | None = None,
    status: str | None = None,
    department: str | None = None,
    category: str | None = None,
    sort: str = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    query = db.query(Grievance)
    if search:
        term = f"%{search}%"
        query = query.filter(or_(Grievance.grievance_id.ilike(term), Grievance.original_complaint.ilike(term)))
    if status:
        query = query.filter(Grievance.status == status)
    if department:
        query = query.filter(Grievance.department == department)
    if category:
        query = query.filter(Grievance.category == category)
    if sort == "oldest":
        query = query.order_by(Grievance.created_at.asc())
    elif sort == "id":
        query = query.order_by(Grievance.grievance_id.asc())
    else:
        query = query.order_by(Grievance.created_at.desc())
    total = query.count()
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [_serialize(row, db) for row in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/grievances/{grievance_id}")
def grievance_detail(grievance_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    subject, role = identity
    query = db.query(Grievance).filter(Grievance.grievance_id == grievance_id)
    if role == "citizen":
        query = query.filter(Grievance.citizen_id == subject)
    grievance = query.first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    return _serialize(grievance, db)


@router.patch("/grievances/{grievance_id}/status")
def update_status(grievance_id: str, payload: StatusInput, officer_id: str = Depends(officer_identity), db: Session = Depends(get_db)):
    grievance = db.query(Grievance).filter(Grievance.grievance_id == grievance_id).first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    if payload.status == "Resolved":
        try:
            agent = ConversationalIntakeAgent(grievance.policy_version)
            category = agent.get_category(grievance.category_id)
            raw_sensitive = category.get("sensitive")
            raw_identity = category.get("identity_hiding")
            raw_auto = category.get("auto_resolution_allowed")
            if raw_sensitive is None or raw_identity is None or raw_auto is None or not str(raw_sensitive).strip() or not str(raw_identity).strip() or not str(raw_auto).strip():
                raise HTTPException(status_code=403, detail="Policy flags unavailable. Human review required.")
            sensitive = str(raw_sensitive).strip().lower() == "true"
            identity_hiding = str(raw_identity).strip().lower() == "true"
            if sensitive:
                raise HTTPException(status_code=403, detail="Sensitive grievances cannot be automatically closed. Human review required.")
            if identity_hiding:
                raise HTTPException(status_code=403, detail="Identity-hiding cases require the authorized human-review workflow.")
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="Policy unavailable. Human review required.") from exc
    grievance.status = payload.status
    history = grievance.status_history_json or []
    event_id = str(uuid.uuid4())
    history.append({"status": payload.status, "note": payload.note, "timestamp": datetime.utcnow().isoformat(), "officer_id": officer_id, "event_id": event_id})
    grievance.status_history_json = history
    Agent4Service(db).queue_grievance_status_notification(grievance_id, event_id)
    db.commit()
    try:
        Agent4Service(db).process_pending_notifications(limit=100)
    except Exception as exc:
        LOGGER.error("Grievance status notification publishing failed (%s).", type(exc).__name__)
    grievance = db.query(Grievance).filter(Grievance.grievance_id == grievance_id).first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    db.refresh(grievance)
    return _serialize(grievance, db)


@router.get("/analytics/overview")
def analytics(officer_id: str = Depends(officer_identity), db: Session = Depends(get_db)):
    rows = db.query(Grievance).all()
    now = datetime.now(timezone.utc)
    pending = sum(r.status == "Submitted" for r in rows)
    in_progress = sum(r.status == "In Progress" for r in rows)
    resolved = sum(r.status == "Resolved" for r in rows)
    overdue = sum(r.due_date is not None and r.due_date.replace(tzinfo=timezone.utc) < now and r.status != "Resolved" for r in rows)
    at_risk = sum(r.due_date is not None and now < r.due_date.replace(tzinfo=timezone.utc) <= now + timedelta(days=2) and r.status != "Resolved" for r in rows)
    agent = ConversationalIntakeAgent("V4")
    sensitive_ids = {c["category_id"] for c in agent.categories if c["sensitive"].lower() == "true" or c["identity_hiding"].lower() == "true" or c["auto_resolution_allowed"].lower() == "false"}
    human_review = sum(r.category_id in sensitive_ids for r in rows)
    daily = {}
    dept = {}
    cats = {}
    statuses = {}
    for row in rows:
        day = row.created_at.date().isoformat()
        daily[day] = daily.get(day, 0) + 1
        dept[row.department or "Unavailable"] = dept.get(row.department or "Unavailable", 0) + 1
        cats[row.category or "Unavailable"] = cats.get(row.category or "Unavailable", 0) + 1
        statuses[row.status] = statuses.get(row.status, 0) + 1
    return {
        "kpis": {"total": len(rows), "pending": pending, "in_progress": in_progress, "resolved": resolved, "overdue": overdue, "at_risk": at_risk, "human_review_required": human_review},
        "daily_trend": [{"date": k, "count": v} for k, v in sorted(daily.items())],
        "department_distribution": [{"name": k, "count": v} for k, v in dept.items()],
        "category_distribution": [{"name": k, "count": v} for k, v in cats.items()],
        "status_distribution": [{"name": k, "count": v} for k, v in statuses.items()],
        "resolution_performance": {"resolved": resolved, "total": len(rows), "rate": round(resolved / len(rows) * 100, 1) if rows else 0},
        "recent_activity": [{"grievance_id": r.grievance_id, "status": r.status, "timestamp": r.updated_at.isoformat()} for r in sorted(rows, key=lambda x: x.updated_at, reverse=True)[:10]],
        "priority_queue": [{"grievance_id": r.grievance_id, "category": r.category, "status": r.status, "due_date": r.due_date.isoformat() if r.due_date else None} for r in sorted(rows, key=lambda x: x.due_date or datetime.max.replace(tzinfo=timezone.utc))[:10]],
    }


@router.get("/grievances/{grievance_id}/attachments")
def grievance_attachments(grievance_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    subject, role = identity
    query = db.query(Grievance).filter(Grievance.grievance_id == grievance_id)
    if role == "citizen":
        query = query.filter(Grievance.citizen_id == subject)
    grievance = query.first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    attachments = db.query(Attachment).filter(Attachment.grievance_id == grievance_id).all()
    return [_attachment(a) for a in attachments]


@router.get("/attachments/{attachment_id}")
def download_attachment(attachment_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    subject, role = identity
    attachment = db.get(Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    if role == "citizen" and attachment.citizen_id != subject:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    path = Path(attachment.stored_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored attachment not found.")
    return FileResponse(path, filename=attachment.original_name, media_type=attachment.mime_type)


def _attachment(row: Attachment) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "mime_type": row.mime_type,
        "size_bytes": row.size_bytes,
        "original_name": row.original_name,
        "created_at": row.created_at.isoformat(),
    }


def _serialize(row: Grievance, db: Session | None = None) -> dict:
    decision_row = db.query(AgentDecision).filter(AgentDecision.grievance_id == row.grievance_id).first() if db else None
    decision = None
    if decision_row:
        decision = {
            "decision": decision_row.decision,
            "human_review_required": decision_row.human_review_required,
            "automated_processing_eligible": decision_row.automated_processing_eligible,
            "auto_close_allowed": decision_row.auto_close_allowed,
            "readiness_score": decision_row.readiness_score,
            "confidence_calibrated": decision_row.confidence_calibrated,
            "required_fields_complete": decision_row.required_fields_complete,
            "field_validation_passed": decision_row.field_validation_passed,
            "unresolved_ambiguity": decision_row.unresolved_ambiguity,
            "sensitive": decision_row.sensitive,
            "identity_hiding": decision_row.identity_hiding,
            "auto_resolution_allowed": decision_row.auto_resolution_allowed,
            "approved_action": decision_row.approved_action,
            "reason_codes": decision_row.reason_codes_json,
            "evaluation": decision_row.evaluation_json,
        }
    return {
        "id": row.id,
        "grievance_id": row.grievance_id,
        "citizen_id": row.citizen_id,
        "original_complaint": row.original_complaint,
        "category_id": row.category_id,
        "category": row.category,
        "subcategory": row.subcategory,
        "location": row.location,
        "department": row.department,
        "policy_version": row.policy_version,
        "status": row.status,
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "structured": row.structured_json,
        "handoff": row.handoff_json,
        "status_history": row.status_history_json,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "attachments": [_attachment(a) for a in db.query(Attachment).filter(Attachment.grievance_id == row.grievance_id).order_by(Attachment.created_at.asc()).all()] if db else [],
        "decision": decision,
    }
