from sqlalchemy.orm import Session

from app.agents.executor.exceptions import ActionAuthorizationError
from app.agents.executor.registry import ToolDefinition
from app.models.auth import Officer
from app.models.grievance import Grievance


def resolve_officer(officer_id: str, db: Session) -> Officer:
    officer = db.get(Officer, officer_id)
    if officer is None:
        raise ActionAuthorizationError("Officer account is unavailable.")
    return officer


def authorize_tool(officer: Officer, tool: ToolDefinition) -> None:
    role = (officer.role or "").casefold()
    if role not in tool.allowed_roles:
        raise ActionAuthorizationError("Officer role is not permitted to execute this action.")


def authorize_grievance_scope(officer: Officer, grievance: Grievance) -> None:
    if (officer.role or "").casefold() == "admin":
        return
    if not officer.department:
        raise ActionAuthorizationError(
            "A department assignment or administrator role is required for this grievance action."
        )
    if (grievance.department or "").casefold() != officer.department.casefold():
        raise ActionAuthorizationError("Officer is not authorized for this grievance department.")
