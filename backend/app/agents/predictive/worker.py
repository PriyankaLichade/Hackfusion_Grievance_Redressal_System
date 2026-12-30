import asyncio
import logging
import os

from app.agents.predictive.service import Agent5Service
from app.db.session import SessionLocal

LOGGER = logging.getLogger(__name__)


def _run_monitoring_cycle() -> None:
    db = SessionLocal()
    try:
        result = Agent5Service(db).run_monitoring()
        if result.get("status") != "SKIPPED_LOCKED":
            LOGGER.info(
                "Agent 5 monitoring cycle completed: considered=%s predicted=%s failed=%s.",
                result.get("considered", 0),
                result.get("predicted", 0),
                result.get("failed", 0),
            )
    except Exception as exc:
        LOGGER.error("Agent 5 monitoring cycle failed (%s).", type(exc).__name__)
    finally:
        db.close()


async def monitor_worker() -> None:
    try:
        interval = max(60, int(os.getenv("AGENT5_MONITOR_INTERVAL_SECONDS", "300")))
    except ValueError:
        LOGGER.error("AGENT5_MONITOR_INTERVAL_SECONDS must be an integer.")
        interval = 300
    while True:
        await asyncio.to_thread(_run_monitoring_cycle)
        await asyncio.sleep(interval)
