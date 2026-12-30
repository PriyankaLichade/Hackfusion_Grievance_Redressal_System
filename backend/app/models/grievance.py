import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Grievance(Base):
    __tablename__ = "grievances"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    grievance_id: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    citizen_id: Mapped[str] = mapped_column(String(36), ForeignKey("citizens.id"), index=True)
    original_complaint: Mapped[str] = mapped_column(Text)
    category_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subcategory: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    policy_version: Mapped[str] = mapped_column(String(16), default="V4")
    status: Mapped[str] = mapped_column(String(32), default="Submitted")
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    structured_json: Mapped[dict] = mapped_column(JSON, default=dict)
    handoff_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status_history_json: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class IntakeSession(Base):
    __tablename__ = "intake_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    citizen_id: Mapped[str] = mapped_column(String(36), ForeignKey("citizens.id"), index=True)
    language: Mapped[str] = mapped_column(String(8), default="en")
    phase: Mapped[str] = mapped_column(String(32), default="understanding")
    state_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("intake_sessions.id"), index=True)
    grievance_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("grievances.grievance_id"), nullable=True, index=True)
    citizen_id: Mapped[str] = mapped_column(String(36), ForeignKey("citizens.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    mime_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column()
    original_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(255), unique=True)
    stored_path: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class AgentDecision(Base):
    __tablename__ = "agent_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    grievance_id: Mapped[str] = mapped_column(String(32), ForeignKey("grievances.grievance_id"), unique=True, index=True)
    policy_version: Mapped[str] = mapped_column(String(16))
    category_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    decision: Mapped[str] = mapped_column(String(32))
    human_review_required: Mapped[bool] = mapped_column()
    automated_processing_eligible: Mapped[bool] = mapped_column()
    auto_close_allowed: Mapped[bool] = mapped_column(default=False)
    category_confidence: Mapped[float | None] = mapped_column(nullable=True)
    confidence_calibrated: Mapped[bool] = mapped_column(default=False)
    readiness_score: Mapped[int] = mapped_column()
    readiness_score_type: Mapped[str] = mapped_column(String(32), default="rule_based")
    required_fields_complete: Mapped[bool] = mapped_column()
    field_validation_passed: Mapped[bool] = mapped_column()
    unresolved_ambiguity: Mapped[bool] = mapped_column()
    sensitive: Mapped[bool | None] = mapped_column(nullable=True)
    identity_hiding: Mapped[bool | None] = mapped_column(nullable=True)
    auto_resolution_allowed: Mapped[bool | None] = mapped_column(nullable=True)
    approved_action: Mapped[str | None] = mapped_column(String(64), nullable=True)
    policy_flags_json: Mapped[dict] = mapped_column(JSON, default=dict)
    evaluation_json: Mapped[dict] = mapped_column(JSON, default=dict)
    reason_codes_json: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)