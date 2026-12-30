from dataclasses import dataclass
from typing import Type

from pydantic import BaseModel

from app.agents.executor.schemas import (
    AssignDepartmentInput,
    AssignOfficerInput,
    GetExecutionStatusInput,
    InternalNoteInput,
    ProcessEscalationInput,
    SendStatusInput,
    TriggerWebhookInput,
    UpdateStatusInput,
)


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    input_schema: Type[BaseModel]
    allowed_roles: frozenset[str]
    risk: str
    preconditions: tuple[str, ...]
    idempotency_strategy: str
    handler: str


TOOL_REGISTRY = {
    tool.name: tool
    for tool in (
        ToolDefinition(
            name="assign_department",
            description="Assign the responsible configured department to an existing grievance.",
            input_schema=AssignDepartmentInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="MEDIUM",
            preconditions=("Agent 2 decision exists", "department matches the approved category mapping"),
            idempotency_strategy="actor and caller idempotency key",
            handler="assign_department",
        ),
        ToolDefinition(
            name="assign_officer",
            description="Assign an eligible officer from the grievance's responsible department.",
            input_schema=AssignOfficerInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="MEDIUM",
            preconditions=("Agent 2 decision exists", "officer is active and belongs to the department"),
            idempotency_strategy="actor and caller idempotency key",
            handler="assign_officer",
        ),
        ToolDefinition(
            name="update_grievance_status",
            description="Apply an authorized grievance status transition and record its history.",
            input_schema=UpdateStatusInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="HIGH for resolution; otherwise MEDIUM",
            preconditions=("transition is legal", "Agent 2 privacy restrictions are respected"),
            idempotency_strategy="actor and caller idempotency key",
            handler="update_grievance_status",
        ),
        ToolDefinition(
            name="add_internal_note",
            description="Store an officer-only internal note without exposing it to citizens.",
            input_schema=InternalNoteInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="MEDIUM",
            preconditions=("actor may access the grievance department"),
            idempotency_strategy="actor and caller idempotency key",
            handler="add_internal_note",
        ),
        ToolDefinition(
            name="trigger_registered_webhook",
            description="Queue a real, registered grievance event for mock, n8n or Zapier delivery.",
            input_schema=TriggerWebhookInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="LOW",
            preconditions=("the requested event is evidenced by persisted application state"),
            idempotency_strategy="actor, event and caller idempotency key",
            handler="trigger_registered_webhook",
        ),
        ToolDefinition(
            name="send_email_status_update",
            description="Queue a localized status email through the configured adapter.",
            input_schema=SendStatusInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="LOW",
            preconditions=("the grievance and its citizen recipient exist"),
            idempotency_strategy="actor, channel and caller idempotency key",
            handler="send_status_update",
        ),
        ToolDefinition(
            name="send_whatsapp_status_update",
            description="Queue a simulated or consent-checked WhatsApp status update.",
            input_schema=SendStatusInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="LOW",
            preconditions=("live delivery requires a verified citizen opt-in and E.164 number"),
            idempotency_strategy="actor, channel and caller idempotency key",
            handler="send_status_update",
        ),
        ToolDefinition(
            name="process_agent5_escalation",
            description="Queue delivery for an existing Agent 5 escalation alert without changing its prediction.",
            input_schema=ProcessEscalationInput,
            allowed_roles=frozenset({"supervisor", "admin"}),
            risk="MEDIUM",
            preconditions=("the referenced Agent 5 alert is persisted and in actor scope"),
            idempotency_strategy="Agent 5 alert id",
            handler="process_agent5_escalation",
        ),
        ToolDefinition(
            name="get_execution_status",
            description="Read an execution result visible to the requesting officer.",
            input_schema=GetExecutionStatusInput,
            allowed_roles=frozenset({"officer", "supervisor", "admin"}),
            risk="LOW",
            preconditions=("actor owns the execution or may access its department"),
            idempotency_strategy="read-only",
            handler="get_execution_status",
        ),
    )
}
