import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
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


class Agent6Assignment(Base):
    __tablename__ = "agent6_assignments"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), unique=True, nullable=False
    )
    department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    officer_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), default="REVIEW_REQUIRED")
    method: Mapped[str] = mapped_column(String(32), default="MANUAL")
    reason: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )


class Agent6OfficerProfile(Base):
    __tablename__ = "agent6_officer_profiles"

    officer_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("officers.id"), primary_key=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    jurisdiction: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )


class Agent6ActionExecution(Base):
    __tablename__ = "agent6_action_executions"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_agent6_execution_idempotency"),
        Index("ix_agent6_execution_grievance_started", "grievance_id", "started_at"),
        Index("ix_agent6_execution_status_started", "status", "started_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    source_agent: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), default="officer")
    actor_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    sanitized_input_json: Mapped[dict] = mapped_column(JSON, default=dict)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="RECEIVED")
    authorization_result: Mapped[str] = mapped_column(String(32), default="PENDING")
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Agent6AssignmentHistory(Base):
    __tablename__ = "agent6_assignment_history"
    __table_args__ = (
        Index("ix_agent6_assignment_history_grievance_time", "grievance_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False
    )
    previous_department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    new_department: Mapped[str | None] = mapped_column(String(255), nullable=True)
    previous_officer_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    new_officer_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    method: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text, default="")
    actor_type: Mapped[str] = mapped_column(String(16), default="officer")
    actor_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    execution_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("agent6_action_executions.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )


class Agent6InternalNote(Base):
    __tablename__ = "agent6_internal_notes"
    __table_args__ = (
        Index("ix_agent6_internal_notes_grievance_time", "grievance_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("grievances.grievance_id"), nullable=False
    )
    note: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=False
    )
    execution_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent6_action_executions.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )


class Agent6Approval(Base):
    __tablename__ = "agent6_approvals"
    __table_args__ = (
        Index("ix_agent6_approvals_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    execution_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent6_action_executions.id"),
        unique=True,
        nullable=False,
    )
    requested_actor_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    approving_actor_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("officers.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Agent6OutboxEvent(Base):
    __tablename__ = "agent6_outbox_events"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_agent6_outbox_idempotency"),
        Index("ix_agent6_outbox_pending", "status", "next_attempt_at"),
        Index("ix_agent6_outbox_aggregate", "aggregate_type", "aggregate_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    event_version: Mapped[int] = mapped_column(Integer, default=1)
    aggregate_type: Mapped[str] = mapped_column(String(32), default="grievance")
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(128), nullable=True)
    delivery_result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Agent6Delivery(Base):
    __tablename__ = "agent6_deliveries"
    __table_args__ = (
        UniqueConstraint("outbox_event_id", name="uq_agent6_delivery_outbox"),
        Index("ix_agent6_delivery_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    outbox_event_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent6_outbox_events.id"), nullable=False
    )
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recipient_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Agent6MockWebhookReceipt(Base):
    __tablename__ = "agent6_mock_webhook_receipts"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    outbox_event_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("agent6_outbox_events.id"),
        unique=True,
        nullable=False,
    )
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow
    )


class Agent6CitizenPreference(Base):
    __tablename__ = "agent6_citizen_preferences"

    citizen_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("citizens.id"), primary_key=True
    )
    whatsapp_opt_in: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    whatsapp_consent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )
