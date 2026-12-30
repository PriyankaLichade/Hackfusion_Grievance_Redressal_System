import asyncio
import logging
import random
import uuid
from datetime import datetime, timedelta
from typing import Callable

import httpx
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.agents.executor.exceptions import DeliveryError
from app.agents.executor.notification_service import deliver_email, deliver_whatsapp
from app.agents.executor.webhook_service import deliver_webhook
from app.core.config import settings
from app.models.execution import (
    Agent6Delivery,
    Agent6MockWebhookReceipt,
    Agent6OutboxEvent,
)
from app.models.grievance import Grievance

LOGGER = logging.getLogger(__name__)


def _claim_one(session_factory: Callable[[], Session], worker_id: str) -> dict | None:
    now = datetime.utcnow()
    db = session_factory()
    try:
        with db.begin():
            row = (
                db.query(Agent6OutboxEvent)
                .filter(
                    or_(
                        (
                            Agent6OutboxEvent.status.in_(("PENDING", "RETRYING"))
                            & (Agent6OutboxEvent.next_attempt_at <= now)
                        ),
                        (
                            (Agent6OutboxEvent.status == "PROCESSING")
                            & (
                                Agent6OutboxEvent.locked_at
                                < now - timedelta(seconds=max(10, settings.AGENT6_WEBHOOK_LOCK_SECONDS))
                            )
                        ),
                    )
                )
                .order_by(Agent6OutboxEvent.created_at.asc())
                .with_for_update(skip_locked=True)
                .first()
            )
            if row is None:
                return None
            row.status = "PROCESSING"
            row.locked_at = now
            row.locked_by = worker_id
            row.attempt_count += 1
            return {
                "id": row.id,
                "event_type": row.event_type,
                "aggregate_id": row.aggregate_id,
                "payload": row.payload_json,
                "channel": row.channel,
                "provider": row.provider,
                "attempt_count": row.attempt_count,
                "max_attempts": row.max_attempts,
            }
    finally:
        db.close()


async def _dispatch(db: Session, event: dict, client: httpx.AsyncClient) -> dict:
    grievance = (
        db.query(Grievance)
        .filter(Grievance.grievance_id == event["aggregate_id"])
        .first()
    )
    if grievance is None:
        raise DeliveryError("GRIEVANCE_UNAVAILABLE")
    if event["channel"] == "webhook":
        return await deliver_webhook(event["provider"], event["payload"], client)
    if event["channel"] == "email":
        return await deliver_email(db, grievance, event["payload"], event["provider"])
    if event["channel"] == "whatsapp":
        return await deliver_whatsapp(
            db, grievance, event["payload"], event["provider"], client
        )
    raise DeliveryError("UNSUPPORTED_DELIVERY_CHANNEL")


def _record_result(
    session_factory: Callable[[], Session], event: dict, result: dict
) -> None:
    db = session_factory()
    try:
        with db.begin():
            row = (
                db.query(Agent6OutboxEvent)
                .filter(Agent6OutboxEvent.id == event["id"])
                .with_for_update()
                .first()
            )
            if row is None or row.status != "PROCESSING":
                return
            delivery = (
                db.query(Agent6Delivery)
                .filter(Agent6Delivery.outbox_event_id == row.id)
                .with_for_update()
                .first()
            )
            if delivery is None:
                delivery = Agent6Delivery(
                    outbox_event_id=row.id,
                    channel=row.channel,
                    provider=row.provider,
                    created_at=datetime.utcnow(),
                )
                db.add(delivery)
            delivery.status = result["status"]
            delivery.attempt_count = row.attempt_count
            delivery.response_status = result.get("response_status")
            delivery.provider_reference = result.get("provider_reference")
            delivery.recipient_reference = result.get("recipient_reference")
            delivery.subject = result.get("subject")
            delivery.content = result.get("content")
            delivery.result_json = result.get("result") or {}
            delivery.last_error = None
            delivery.last_attempt_at = datetime.utcnow()
            if result["status"] in {"ACCEPTED", "DELIVERED", "SIMULATED"}:
                delivery.accepted_at = datetime.utcnow()
                row.status = result["status"]
                row.delivered_at = datetime.utcnow()
            else:
                row.status = result["status"]
            row.delivery_result_json = {
                "status": result["status"],
                "provider_reference": result.get("provider_reference"),
                "response_status": result.get("response_status"),
            }
            row.last_error = None
            row.locked_at = None
            row.locked_by = None
            if row.channel == "webhook" and row.provider == "mock":
                receipt = (
                    db.query(Agent6MockWebhookReceipt)
                    .filter(Agent6MockWebhookReceipt.outbox_event_id == row.id)
                    .first()
                )
                if receipt is None:
                    db.add(
                        Agent6MockWebhookReceipt(
                            outbox_event_id=row.id,
                            event_id=row.payload_json["event_id"],
                            event_type=row.event_type,
                            payload_json=row.payload_json,
                        )
                    )
    finally:
        db.close()


def _record_failure(
    session_factory: Callable[[], Session], event: dict, error: DeliveryError
) -> None:
    db = session_factory()
    try:
        with db.begin():
            row = (
                db.query(Agent6OutboxEvent)
                .filter(Agent6OutboxEvent.id == event["id"])
                .with_for_update()
                .first()
            )
            if row is None or row.status != "PROCESSING":
                return
            delivery = (
                db.query(Agent6Delivery)
                .filter(Agent6Delivery.outbox_event_id == row.id)
                .with_for_update()
                .first()
            )
            if delivery is None:
                delivery = Agent6Delivery(
                    outbox_event_id=row.id,
                    channel=row.channel,
                    provider=row.provider,
                )
                db.add(delivery)
            delivery.status = "RETRYING" if error.retryable else "FAILED"
            delivery.attempt_count = row.attempt_count
            delivery.response_status = error.response_status
            delivery.last_error = error.code
            delivery.last_attempt_at = datetime.utcnow()
            row.last_error = error.code
            row.locked_at = None
            row.locked_by = None
            if error.retryable and row.attempt_count < row.max_attempts:
                delay = min(
                    3600,
                    2 ** min(row.attempt_count, 10),
                ) * random.uniform(0.8, 1.2)
                row.status = "RETRYING"
                row.next_attempt_at = datetime.utcnow() + timedelta(seconds=delay)
            else:
                row.status = "FAILED"
                delivery.status = "FAILED"
    finally:
        db.close()


async def process_one(
    session_factory: Callable[[], Session],
    client: httpx.AsyncClient,
    worker_id: str | None = None,
) -> dict:
    claimed = _claim_one(session_factory, worker_id or str(uuid.uuid4()))
    if claimed is None:
        return {"status": "IDLE"}
    db = session_factory()
    try:
        result = await _dispatch(db, claimed, client)
    except DeliveryError as exc:
        db.rollback()
        _record_failure(session_factory, claimed, exc)
        return {
            "status": "RETRYING" if exc.retryable and claimed["attempt_count"] < claimed["max_attempts"] else "FAILED",
            "error_code": exc.code,
        }
    except Exception as exc:
        db.rollback()
        LOGGER.error("Agent 6 event delivery failed (%s).", type(exc).__name__)
        _record_failure(
            session_factory,
            claimed,
            DeliveryError("UNEXPECTED_DELIVERY_ERROR", retryable=True),
        )
        return {"status": "RETRYING", "error_code": "UNEXPECTED_DELIVERY_ERROR"}
    finally:
        db.close()
    _record_result(session_factory, claimed, result)
    return {
        "status": result["status"],
        "channel": claimed["channel"],
        "event_type": claimed["event_type"],
    }


async def run_worker(session_factory: Callable[[], Session]) -> None:
    worker_id = str(uuid.uuid4())
    interval = max(1, settings.AGENT6_WORKER_POLL_SECONDS)
    timeout = httpx.Timeout(
        timeout=max(1.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS),
        connect=min(3.0, max(1.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS)),
        read=max(1.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS),
        write=max(1.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS),
        pool=min(3.0, max(1.0, settings.AGENT6_WEBHOOK_TIMEOUT_SECONDS)),
    )
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        while True:
            try:
                result = await process_one(session_factory, client, worker_id)
                if result["status"] == "IDLE":
                    await asyncio.sleep(interval)
                elif result["status"] in {"FAILED", "RETRYING"}:
                    LOGGER.warning(
                        "Agent 6 delivery event %s ended in %s (%s).",
                        result.get("event_type"),
                        result["status"],
                        result.get("error_code"),
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("Agent 6 worker cycle failed (%s).", type(exc).__name__)
                await asyncio.sleep(interval)
