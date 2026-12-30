
from fastapi import FastAPI

app = FastAPI(
    title="HackFusion Grievance AI",
    description="Multilingual Agentic AI Grievance Redressal System",
    version="1.0.0"
)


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
