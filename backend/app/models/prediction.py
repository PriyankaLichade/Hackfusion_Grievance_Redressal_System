import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Agent5Prediction(Base):
    __tablename__ = "agent5_predictions"
    __table_args__ = (
        UniqueConstraint("prediction_key", name="uq_agent5_prediction_key"),
        CheckConstraint(
            "risk_score IS NULL OR (risk_score >= 0 AND risk_score <= 100)",
            name="ck_agent5_prediction_risk_score",
        ),
        CheckConstraint(
            "conditional_breach_estimate IS NULL OR "
            "(conditional_breach_estimate >= 0 AND conditional_breach_estimate <= 1)",
            name="ck_agent5_conditional_breach_estimate",
        ),
        Index("ix_agent5_predictions_department_time", "department", "predicted_at"),
        Index("ix_agent5_predictions_risk_time", "risk_level", "predicted_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    prediction_key: Mapped[str] = mapped_column(String(160), nullable=False)
    department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    submission_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sla_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    elapsed_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    remaining_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    predicted_resolution_hours: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    conditional_breach_estimate: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    risk_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk_score_type: Mapped[str] = mapped_column(
        String(48), default="STATISTICAL_ESTIMATE_NOT_CALIBRATED"
    )
    risk_level: Mapped[str] = mapped_column(String(16), default="UNKNOWN")
    breach_classification: Mapped[str] = mapped_column(String(32), default="UNAVAILABLE")
    cohort_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    historical_sample_size: Mapped[int] = mapped_column(Integer, default=0)
    historical_completed_count: Mapped[int] = mapped_column(Integer, default=0)
    historical_censored_count: Mapped[int] = mapped_column(Integer, default=0)
    data_reliability: Mapped[str] = mapped_column(String(48), default="LOW")
    prediction_method_version: Mapped[str] = mapped_column(String(64))
    prediction_method: Mapped[str] = mapped_column(String(64))
    explanation: Mapped[str] = mapped_column(Text, default="")
    recommended_intervention: Mapped[str] = mapped_column(Text, default="")
    factors_json: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    predicted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )


class Agent5EscalationAlert(Base):
    __tablename__ = "agent5_escalation_alerts"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_agent5_alert_idempotency_key"),
        Index("ix_agent5_alert_department_created", "department", "created_at"),
        Index("ix_agent5_alert_delivery_status", "delivery_status", "created_at"),
        Index("ix_agent5_alert_grievance_stage", "grievance_id", "escalation_stage"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    prediction_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent5_predictions.id"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category: Mapped[str | None] = mapped_column(String(255), nullable=True)
    risk_level: Mapped[str] = mapped_column(String(16))
    alert_type: Mapped[str] = mapped_column(String(32))
    escalation_stage: Mapped[str] = mapped_column(String(48))
    sla_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    remaining_hours: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(Text)
    recommendation: Mapped[str] = mapped_column(Text)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    recipient_role: Mapped[str] = mapped_column(String(48))
    recipient_ids_json: Mapped[list] = mapped_column(JSON, default=list)
    delivery_status: Mapped[str] = mapped_column(String(32), default="PENDING")
    delivery_note: Mapped[str] = mapped_column(Text, default="")
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acknowledged_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )


class Agent5AlertEvent(Base):
    __tablename__ = "agent5_alert_events"
    __table_args__ = (
        Index("ix_agent5_alert_events_alert_time", "alert_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    alert_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent5_escalation_alerts.id"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(48))
    actor_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    delivery_status: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )


class Agent5MonitorLock(Base):
    __tablename__ = "agent5_monitor_locks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    lease_owner: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )