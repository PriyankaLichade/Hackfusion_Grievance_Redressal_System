from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExecuteActionInput(StrictInput):
    action_name: str = Field(min_length=1, max_length=64)
    grievance_id: str | None = Field(default=None, min_length=1, max_length=32)
    idempotency_key: str = Field(min_length=8, max_length=128)
    parameters: dict[str, Any] = Field(default_factory=dict)


class AssignDepartmentInput(StrictInput):
    department: str = Field(min_length=2, max_length=255)
    reason: str = Field(min_length=3, max_length=500)


class AssignOfficerInput(StrictInput):
    officer_id: str | None = Field(default=None, min_length=1, max_length=36)
    reason: str = Field(min_length=3, max_length=500)


class UpdateStatusInput(StrictInput):
    status: Literal["Submitted", "In Progress", "Escalated", "Resolved"]
    reason: str = Field(min_length=3, max_length=500)
    public_note: str | None = Field(default=None, max_length=500)


class InternalNoteInput(StrictInput):
    note: str = Field(min_length=1, max_length=4000)

    @field_validator("note")
    @classmethod
    def note_must_have_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Internal note cannot be empty.")
        return value.strip()


class TriggerWebhookInput(StrictInput):
    event_type: Literal[
        "grievance.registered",
        "grievance.department_assigned",
        "grievance.officer_assigned",
        "grievance.status_changed",
        "grievance.resolved",
        "incident.association_updated",
        "sla.escalation_created",
        "action.execution_completed",
    ]
    provider: Literal["mock", "n8n", "zapier"] = "mock"


class SendStatusInput(StrictInput):
    channel: Literal["email", "whatsapp"]


class ProcessEscalationInput(StrictInput):
    alert_id: str = Field(min_length=1, max_length=36)


class GetExecutionStatusInput(StrictInput):
    execution_id: str = Field(min_length=1, max_length=36)


class DepartmentAssignmentRequest(StrictInput):
    department: str = Field(min_length=2, max_length=255)
    reason: str = Field(min_length=3, max_length=500)


class OfficerAssignmentRequest(StrictInput):
    officer_id: str | None = Field(default=None, min_length=1, max_length=36)
    reason: str = Field(min_length=3, max_length=500)


class GrievanceStatusRequest(StrictInput):
    status: Literal["Submitted", "In Progress", "Escalated", "Resolved"]
    reason: str = Field(min_length=3, max_length=500)
    public_note: str | None = Field(default=None, max_length=500)


class InternalNoteRequest(StrictInput):
    note: str = Field(min_length=1, max_length=4000)


class ApprovalDecisionRequest(StrictInput):
    reason: str = Field(min_length=3, max_length=500)


class WhatsAppPreferenceRequest(StrictInput):
    opted_in: bool


class ActionStatusResponse(BaseModel):
    execution_id: str
    action_name: str
    status: str
    result: dict[str, Any] = Field(default_factory=dict)
