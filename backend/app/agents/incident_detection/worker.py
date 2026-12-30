import asyncio
import logging
import os

from app.agents.incident_detection.service import Agent4Service
from app.db.session import SessionLocal

LOGGER = logging.getLogger(__name__)


def _process_due_work() -> None:
    db = SessionLocal()
    try:
        service = Agent4Service(db)
        service.process_pending_propagations()
        service.process_pending_notifications()
        service.retry_detections()
    except Exception as exc:
        LOGGER.error("Agent 4 retry worker cycle failed (%s).", type(exc).__name__)
    finally:
        db.close()


async def retry_worker() -> None:
    try:
        interval = max(5, int(os.getenv("AGENT4_RETRY_INTERVAL_SECONDS", "15")))
    except ValueError:
        LOGGER.error("AGENT4_RETRY_INTERVAL_SECONDS must be an integer.")
        interval = 15
    while True:
        await asyncio.to_thread(_process_due_work)
        await asyncio.sleep(interval)
