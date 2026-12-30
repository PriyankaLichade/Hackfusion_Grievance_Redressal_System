import hashlib
import uuid
from datetime import datetime
from typing import Iterable

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.execution import Agent6OutboxEvent
from app.models.grievance import Grievance

ALLOWED_EVENT_TYPES = {
    "grievance.registered",
    "grievance.department_assigned",
    "grievance.officer_assigned",
    "grievance.status_changed",
    "grievance.resolved",
    "incident.association_updated",
    "sla.escalation_created",
    "action.execution_completed",
    "assignment.review_required",
}


def _webhook_provider(requested: str | None = None) -> str:
    configured = (requested or settings.AGENT6_WEBHOOK_PROVIDER or "mock").casefold()
    mode = settings.AGENT6_EXTERNAL_MODE.casefold()
    if settings.AGENT6_DRY_RUN or mode == "mock":
        return "mock"
    if configured not in {"n8n", "zapier"} or configured != mode:
        raise ValueError("Webhook provider is not enabled by the trusted configuration.")
    return configured


def _safe_metadata(metadata: dict | None) -> dict:
    if not metadata:
        return {}
    allowed = {
        "execution_id",
        "alert_id",
        "risk_level",
        "escalation_stage",
        "officer_assignment_status",
        "assignment_reason_code",
        "status",
        "previous_status",
        "target_kind",
        "officer_assigned",
    }
    return {key: value for key, value in metadata.items() if key in allowed}


def queue_event(
    db: Session,
    grievance: Grievance,
    event_type: str,
    idempotency_key: str,
    *,
    channels: Iterable[str] = ("webhook",),
    webhook_provider: str | None = None,
    metadata: dict | None = None,
) -> list[Agent6OutboxEvent]:
    if event_type not in ALLOWED_EVENT_TYPES:
        raise ValueError("Unsupported Agent 6 event type.")
    if not idempotency_key or len(idempotency_key) > 120:
        raise ValueError("Invalid event idempotency key.")

    event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key))
    created_at = datetime.utcnow()
    approved_metadata = _safe_metadata(metadata)
    envelope = {
        "event_id": event_id,
        "event_type": event_type,
        "event_version": 1,
        "occurred_at": created_at.isoformat() + "Z",
        "source": "JANSEVA_AGENT6",
        "correlation_id": grievance.grievance_id,
        "grievance": {
            "grievance_id": grievance.grievance_id,
            "category": grievance.category,
            "subcategory": grievance.subcategory,
            "department": grievance.department,
            "status": grievance.status,
            "created_at": grievance.created_at.isoformat() if grievance.created_at else None,
        },
        "assignment": {
            "department": grievance.department,
            "officer_assigned": approved_metadata.get("officer_assigned"),
        },
        "metadata": approved_metadata,
    }

    queued: list[Agent6OutboxEvent] = []
    for channel in dict.fromkeys(channels):
        if channel == "webhook":
            provider = _webhook_provider(webhook_provider)
        elif channel == "email":
            provider = "mock" if settings.AGENT6_DRY_RUN else settings.AGENT6_EMAIL_MODE.casefold()
            if provider not in {"mock", "smtp"}:
                raise ValueError("Email delivery mode must be mock or smtp.")
        elif channel == "whatsapp":
            provider = "mock" if settings.AGENT6_DRY_RUN else settings.AGENT6_WHATSAPP_MODE.casefold()
            if provider not in {"mock", "meta"}:
                raise ValueError("WhatsApp delivery mode must be mock or meta.")
        else:
            raise ValueError("Unsupported Agent 6 delivery channel.")

        row_key = f"{idempotency_key}:{channel}:{provider}"
        if len(row_key) > 160:
            row_key = hashlib.sha256(row_key.encode("utf-8")).hexdigest()
        existing = (
            db.query(Agent6OutboxEvent)
            .filter(Agent6OutboxEvent.idempotency_key == row_key)
            .first()
        )
        if existing is not None:
            queued.append(existing)
            continue
        row = Agent6OutboxEvent(
            event_type=event_type,
            event_version=1,
            aggregate_type="grievance",
            aggregate_id=grievance.grievance_id,
            payload_json=envelope,
            channel=channel,
            provider=provider,
            idempotency_key=row_key,
            status="PENDING",
            attempt_count=0,
            max_attempts=max(1, settings.AGENT6_MAX_RETRIES),
        )
        db.add(row)
        queued.append(row)
    db.flush()
    return queued


def queue_status_notifications(
    db: Session,
    grievance: Grievance,
    event_type: str,
    event_key: str,
    *,
    metadata: dict | None = None,
) -> list[Agent6OutboxEvent]:
    return queue_event(
        db,
        grievance,
        event_type,
        event_key,
        channels=("webhook", "email", "whatsapp"),
        metadata=metadata,
    )
