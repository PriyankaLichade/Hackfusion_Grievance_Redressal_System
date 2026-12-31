# JANSEVA AI – Intelligent Grievance Redressal System

An AI-powered, multilingual and intelligent grievance redressal platform designed to simplify complaint registration, automate grievance evaluation, identify duplicate incidents, and enable proactive grievance resolution.

## About the Project

JANSEVA AI aims to make public grievance redressal more accessible, transparent, efficient and citizen-centric.

The platform enables citizens to submit complaints through conversational interaction, receive assistance in multiple languages, and track their grievance status.

It uses a multi-agent AI architecture where specialized agents collaborate to process complaints, evaluate policies, retrieve historical cases, detect duplicate incidents, predict SLA breaches and support administrative execution.

## Key Features

- **Multilingual Grievance Registration:** Register complaints using text and voice interaction.
- **Conversational AI Intake:** Collect complaint information through guided conversations and reduce repetitive questions.
- **Intelligent Complaint Classification:** Extract complaint details and identify relevant categories and departments.
- **Policy-Based Decision Evaluation:** Evaluate grievances using policy rules and eligibility criteria.
- **Historical Case Retrieval:** Retrieve relevant previous grievances using multilingual semantic search.
- **Duplicate Incident Detection:** Identify related complaints using semantic, geographical and temporal similarity.
- **Predictive SLA Monitoring:** Identify grievances at risk of missing resolution deadlines.
- **Proactive Escalation:** Generate alerts for potential SLA breaches and recurring issues.
- **Administrative Dashboard:** Support officers in monitoring and managing grievances.
- **Audit and Execution Support:** Enable controlled administrative actions with execution tracking.

## Multi-Agent Architecture

JANSEVA AI follows a specialized multi-agent architecture consisting of six agents.

### Agent 1 – Conversational Intake Agent

Responsible for interacting with citizens and collecting grievance information.

Responsibilities:
- Multilingual conversational interaction.
- Text-based and voice-based complaint registration.
- Structured information extraction.
- Identification of missing complaint details.
- Confirmation before final grievance submission.

### Agent 2 – Policy and Decision Evaluation Agent

Evaluates grievances against predefined policies and decision rules.

Responsibilities:
- Complaint classification and policy evaluation.
- Department identification.
- Eligibility and rule-based decision support.
- Confidence assessment.
- Decision explanation and review handling.

### Agent 3 – Evidence-Based Case Memory Agent

Uses historical grievance records to retrieve relevant cases and provide contextual information.

Responsibilities:
- Multilingual semantic search.
- Historical grievance retrieval.
- Similar case identification.
- Contextual evidence for decision-making.
- Privacy-aware case indexing.

**Technology:** Multilingual E5 embeddings, PostgreSQL and pgvector-based vector retrieval infrastructure.

### Agent 4 – Duplicate Detection and Incident Clustering Agent

Identifies multiple complaints referring to the same underlying incident.

Responsibilities:
- Semantic similarity analysis.
- Geographical similarity evaluation.
- Temporal similarity analysis.
- Incident grouping and association.
- Prevention of silent grievance drops.
- Preservation of individual grievance records and histories.

### Agent 5 – Predictive Intelligence and Proactive SLA Escalation Agent

Provides predictive insights to support timely grievance resolution.

Responsibilities:
- SLA breach risk identification.
- Historical resolution-time analysis.
- Detection of recurring grievance patterns.
- Proactive escalation alerts.
- Department-level bottleneck insights.

### Agent 6 – Agentic Tools and Autonomous Backend Execution Agent

Designed to support controlled administrative execution through predefined backend tools.

Planned responsibilities:
- Department assignment.
- Officer assignment.
- Grievance status updates.
- Mock webhook execution.
- Mock email and WhatsApp notifications.
- Execution history and audit tracking.

*Agent 6 is under development.*

## System Architecture

The platform consists of the following major layers:

1. **Citizen Interface:** Provides conversational grievance registration and complaint tracking.
2. **Officer Interface:** Enables grievance management, monitoring and administrative actions.
3. **Backend API Layer:** Handles authentication, requests, database operations and agent communication.
4. **Multi-Agent Intelligence Layer:** Processes complaints through specialized AI agents.
5. **Data Layer:** Maintains grievance records, historical case information and vector embeddings.
6. **Monitoring and Decision Support:** Supports SLA monitoring, duplicate detection and administrative insights.

## Technology Stack

| Component | Technologies |
|---|---|
| Backend | Python, FastAPI |
| Frontend | React, Vite |
| Database ORM | SQLAlchemy |
| Primary Database | SQLite |
| Case Memory Database | PostgreSQL, pgvector |
| Semantic Embeddings | Multilingual E5 |
| AI Architecture | Multi-Agent System |
| API Testing | Swagger UI, Postman |
| Version Control | Git, GitHub |

## Project Structure

```text
HackFusion-Grievance-AI/
│
├── backend/
│   ├── app/
│   │   ├── agents/
│   │   │   ├── case_memory/
│   │   │   └── duplicate/
│   │   ├── core/
│   │   ├── models/
│   │   ├── main.py
│   │   ├── api.py
│   │   ├── intake_api.py
│   │   └── agent2_api.py
│   │
│   ├── requirements.txt
│   └── .env
│
├── frontend/
│
├── datasets/
│
├── .gitignore
└── README.md
```

*The structure above is representative; additional project files and modules may be present.*

## Installation and Setup

### Prerequisites

Install the following:

- Python 3.11 or compatible version
- Node.js and npm
- Git
- PostgreSQL with pgvector, if using the historical case-memory database

### 1. Clone the Repository

```bash
git clone https://github.com/PriyankaLichade/Hackfusion_Grievance_Redressal_System.git

cd Hackfusion_Grievance_Redressal_System
```

### 2. Backend Setup

Create a virtual environment:

```bash
python -m venv .venv
```

Activate it on Windows:

```powershell
.venv\Scripts\Activate.ps1
```

Install dependencies:

```bash
pip install -r backend/requirements.txt
```

Configure the required environment variables according to the backend configuration.

### 3. Database Configuration

Configure the primary application database and historical case-memory database using the project's database settings.

Ensure the required database services and tables are initialized before starting the application.

Do not commit database credentials or private database files to GitHub.

### 4. Start the Backend

From the project root:

```bash
cd backend
uvicorn app.main:app --reload
```

Backend API:

`http://127.0.0.1:8000`

Swagger API documentation:

`http://127.0.0.1:8000/docs`

### 5. Frontend Setup

Open a separate terminal:

```bash
cd frontend
npm install
npm run dev
```

Open the local URL displayed by Vite in the terminal.

*The frontend commands assume the frontend directory contains a Vite package configuration.*

## Team Collaboration

The project uses Git and GitHub for collaborative development.

### Clone the Repository

```bash
git clone https://github.com/PriyankaLichade/Hackfusion_Grievance_Redressal_System.git
```

### Create a Separate Branch

```bash
git checkout -b feature-name
```

### Commit and Push Changes

```bash
git add .
git commit -m "Describe your changes"
git push -u origin feature-name
```

### Pull Request Workflow

1. Create a feature branch.
2. Implement and test the assigned module.
3. Push the branch to GitHub.
4. Create a Pull Request.
5. Review and resolve conflicts.
6. Merge approved changes into the main branch.

**Important:** Do not commit `.env` files, credentials, virtual environments or private database files.

## Project Objectives

- Improve accessibility of public grievance registration.
- Reduce manual effort in complaint processing.
- Improve the accuracy of grievance classification and routing.
- Identify duplicate and related incidents without losing individual complaints.
- Predict potential SLA violations before deadlines are missed.
- Improve administrative
