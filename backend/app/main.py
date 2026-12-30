
import asyncio

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import router
from app.agent2_api import router as agent2_router
from app.agent3_api import router as agent3_router
from app.agent5_api import router as agent5_router
from app.agent6_api import router as agent6_router
from app.agents.predictive.worker import monitor_worker
from app.agents.incident_detection.worker import retry_worker
from app.db.base import Base
from app.db.session import engine
from app.intake_api import router as intake_router
from app.models import auth, execution as _execution, grievance, incident, prediction as _prediction
from app.agent4_api import router as agent4_router

app = FastAPI(
    title="HackFusion Grievance AI",
    description="Multilingual Agentic AI Grievance Redressal System",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)
app.include_router(intake_router)
app.include_router(agent2_router)
app.include_router(agent3_router)
app.include_router(agent4_router)
app.include_router(agent5_router)
app.include_router(agent6_router)


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)
    app.state.agent4_retry_task = asyncio.create_task(retry_worker())
    app.state.agent5_monitor_task = asyncio.create_task(monitor_worker())


@app.on_event("shutdown")
async def shutdown():
    for task_name in ("agent4_retry_task", "agent5_monitor_task"):
        task = getattr(app.state, task_name, None)
        if task is None:
            continue
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@app.get("/")
def root():
    return {
        "message": "Welcome to HackFusion Grievance AI",
        "status": "running"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": "HackFusion Grievance AI"
    }
