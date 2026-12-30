import hashlib
import uuid
from datetime import datetime

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.agents.executor.exceptions import ActionConflictError, ActionNotFoundError
from app.agents.executor.outbox_service import queue_event
from app.agents.intake.agent import ConversationalIntakeAgent
from app.models.auth import Officer
from app.models.execution import (
    Agent6ActionExecution,
    Agent6Assignment,
    Agent6AssignmentHistory,
    Agent6OfficerProfile,
)
from app.models.grievance import AgentDecision, Grievance


def _expected_department(grievance: Grievance, db: Session) -> tuple[str | None, str]:
    decision = (
        db.query(AgentDecision)
        .filter(AgentDecision.grievance_id == grievance.grievance_id)
        .first()
    )
    if decision is None or not decision.category_id:
        return None, "Agent 2 decision or approved category is unavailable."
    if decision.category_id != grievance.category_id:
        return None, "Agent 2 category differs from the registered grievance category."
    try:
        category = ConversationalIntakeAgent(grievance.policy_version).get_category(
            decision.category_id
        )
    except (FileNotFoundError, ValueError):
        return None, "Configured category-to-department mapping is unavailable."
    department = (category.get("responsible_department") or "").strip()
    if not department:
        return None, "No responsible department is configured for this category."
    if grievance.department and grievance.department.casefold() != department.casefold():
        return None, "Stored department conflicts with the Agent 2 category mapping."
    return department, ""


def _profile_is_active(officer: Officer, db: Session) -> bool:
    profile = db.get(Agent6OfficerProfile, officer.id)
    return profile is None or profile.is_active


def _eligible_officers(department: str, grievance: Grievance, db: Session) -> list[Officer]:
    officers = (
        db.query(Officer)
        .filter(
            func.lower(Officer.department) == department.casefold(),
            func.lower(Officer.role).in_(("officer", "supervisor")),
        )
        .order_by(Officer.id.asc())
        .with_for_update()
        .all()
    )
    eligible = []
    for officer in officers:
        if not _profile_is_active(officer, db):
            continue
        profile = db.get(Agent6OfficerProfile, officer.id)
        if profile and profile.jurisdiction:
            location = (grievance.location or "").casefold()
            if not location or profile.jurisdiction.casefold() not in location:
                continue
        eligible.append(officer)
    if not eligible:
        return []
    counts = dict(
        db.query(Agent6Assignment.officer_id, func.count(Agent6Assignment.id))
        .join(Grievance, Grievance.grievance_id == Agent6Assignment.grievance_id)
        .filter(
            Agent6Assignment.status == "ASSIGNED",
            Grievance.status != "Resolved",
            Agent6Assignment.officer_id.in_([officer.id for officer in eligible]),
        )
        .group_by(Agent6Assignment.officer_id)
        .all()
    )
    return sorted(eligible, key=lambda officer: (counts.get(officer.id, 0), officer.id))


def _append_history(
    db: Session,
    grievance: Grievance,
    assignment: Agent6Assignment,
    *,
    method: str,
    reason: str,
    actor_id: str | None,
    actor_type: str,
    execution_id: str | None,
) -> None:
    db.add(
        Agent6AssignmentHistory(
            grievance_id=grievance.grievance_id,
            previous_department=None,
            new_department=assignment.department,
            previous_officer_id=None,
            new_officer_id=assignment.officer_id,
            method=method,
            reason=reason,
            actor_type=actor_type,
            actor_id=actor_id,
            execution_id=execution_id,
        )
    )


def assign_department(
    db: Session,
    grievance: Grievance,
    requested_department: str,
    reason: str,
    actor_id: str | None,
    execution_id: str,
    *,
    actor_type: str = "officer",
    method: str = "MANUAL",
) -> dict:
    expected, review_reason = _expected_department(grievance, db)
    if expected is None:
        raise ActionConflictError(review_reason)
    if requested_department.strip().casefold() != expected.casefold():
        raise ActionConflictError(
            "Requested department does not match the configured Agent 2 category mapping."
        )

    assignment = (
        db.query(Agent6Assignment)
        .filter(Agent6Assignment.grievance_id == grievance.grievance_id)
        .with_for_update()
        .first()
    )
    previous_department = assignment.department if assignment else grievance.department
    previous_officer_id = assignment.officer_id if assignment else None
    if assignment is None:
        assignment = Agent6Assignment(
            grievance_id=grievance.grievance_id,
            department=expected,
            officer_id=None,
            status="DEPARTMENT_ASSIGNED",
            method=method,
            reason=reason.strip(),
        )
        db.add(assignment)
    else:
        if assignment.department and assignment.department.casefold() != expected.casefold():
            raise ActionConflictError(
                "Existing assignment conflicts with the configured category mapping; supervisor review is required."
            )
        assignment.department = expected
        assignment.method = method
        assignment.reason = reason.strip()
        assignment.updated_at = datetime.utcnow()

    grievance.department = expected
    grievance.updated_at = datetime.utcnow()
    if previous_department is None or previous_department.casefold() != expected.casefold():
        db.flush()
        db.add(
            Agent6AssignmentHistory(
                grievance_id=grievance.grievance_id,
                previous_department=previous_department,
                new_department=expected,
                previous_officer_id=previous_officer_id,
                new_officer_id=assignment.officer_id,
                method=method,
                reason=reason.strip(),
                actor_type=actor_type,
                actor_id=actor_id,
                execution_id=execution_id,
            )
        )
        queue_event(
            db,
            grievance,
            "grievance.department_assigned",
            f"department-assigned:{execution_id}",
            channels=("webhook", "email", "whatsapp"),
            metadata={"execution_id": execution_id, "officer_assigned": bool(assignment.officer_id)},
        )
    return {
        "grievance_id": grievance.grievance_id,
        "department": expected,
        "assigned_officer_id": assignment.officer_id,
        "assignment_status": assignment.status,
        "method": assignment.method,
        "verified": True,
    }


def assign_officer(
    db: Session,
    grievance: Grievance,
    officer_id: str | None,
    reason: str,
    actor_id: str | None,
    execution_id: str,
    *,
    actor_type: str = "officer",
    method: str = "MANUAL",
) -> dict:
    department, review_reason = _expected_department(grievance, db)
    if department is None:
        raise ActionConflictError(review_reason)
    if not grievance.department or grievance.department.casefold() != department.casefold():
        raise ActionConflictError("Department assignment must be verified before officer assignment.")

    candidates = _eligible_officers(department, grievance, db)
    chosen = None
    if officer_id:
        chosen = next((officer for officer in candidates if officer.id == officer_id), None)
        if chosen is None:
            raise ActionConflictError(
                "Officer is inactive, ineligible, outside the responsible department, or jurisdiction."
            )
    elif candidates:
        chosen = candidates[0]

    assignment = (
        db.query(Agent6Assignment)
        .filter(Agent6Assignment.grievance_id == grievance.grievance_id)
        .with_for_update()
        .first()
    )
    if assignment is None:
        assignment = Agent6Assignment(
            grievance_id=grievance.grievance_id,
            department=department,
            status="OFFICER_PENDING",
            method=method,
            reason=reason.strip(),
        )
        db.add(assignment)
    previous_officer_id = assignment.officer_id
    assignment.department = department
    assignment.officer_id = chosen.id if chosen else None
    assignment.status = "ASSIGNED" if chosen else "OFFICER_PENDING"
    assignment.method = method
    assignment.reason = reason.strip() if chosen else (
        "No active officer is configured for the responsible department."
    )
    assignment.updated_at = datetime.utcnow()
    db.flush()
    if previous_officer_id != assignment.officer_id:
        db.add(
            Agent6AssignmentHistory(
                grievance_id=grievance.grievance_id,
                previous_department=department,
                new_department=department,
                previous_officer_id=previous_officer_id,
                new_officer_id=assignment.officer_id,
                method=method if chosen else "REVIEW_REQUIRED",
                reason=reason.strip() if chosen else assignment.reason,
                actor_type=actor_type,
                actor_id=actor_id,
                execution_id=execution_id,
            )
        )

    if chosen:
        queue_event(
            db,
            grievance,
            "grievance.officer_assigned",
            f"officer-assigned:{execution_id}",
            channels=("webhook", "email", "whatsapp"),
            metadata={"execution_id": execution_id, "officer_assigned": True},
        )
        return {
            "grievance_id": grievance.grievance_id,
            "department": department,
            "assigned_officer_id": chosen.id,
            "assignment_status": "ASSIGNED",
            "assignment_reason": "Least-loaded active officer selected within the configured department and jurisdiction.",
        }

    queue_event(
        db,
        grievance,
        "assignment.review_required",
        f"assignment-review:{execution_id}",
        channels=("webhook", "email"),
        metadata={
            "execution_id": execution_id,
            "assignment_reason_code": "NO_ELIGIBLE_OFFICER",
            "target_kind": "department_supervisors",
        },
    )
    return {
        "grievance_id": grievance.grievance_id,
        "department": department,
        "assigned_officer_id": None,
        "assignment_status": "OFFICER_PENDING",
        "reason": "No active officer is configured for the responsible department; supervisor review is required.",
    }


def initialize_registered_grievance(db: Session, grievance_id: str) -> dict:
    if db.in_transaction():
        db.commit()
    try:
        with db.begin():
            grievance = (
                db.query(Grievance)
                .filter(Grievance.grievance_id == grievance_id)
                .with_for_update()
                .first()
            )
            if grievance is None:
                raise ActionNotFoundError("Registered grievance is unavailable.")
            existing_execution = (
                db.query(Agent6ActionExecution)
                .filter(
                    Agent6ActionExecution.idempotency_key
                    == f"agent1-registration:{grievance_id}"
                )
                .first()
            )
            if existing_execution:
                return existing_execution.result_json or {"status": existing_execution.status}

            decision = (
                db.query(AgentDecision)
                .filter(AgentDecision.grievance_id == grievance_id)
                .first()
            )
            execution_id = str(uuid.uuid4())
            execution = Agent6ActionExecution(
                id=execution_id,
                grievance_id=grievance_id,
                tool_name="assign_department",
                source_agent="agent1",
                actor_type="system",
                actor_id=None,
                sanitized_input_json={"automatic": True},
                input_hash=hashlib.sha256(grievance_id.encode()).hexdigest(),
                status="VALIDATING",
                authorization_result="SYSTEM_POLICY",
                idempotency_key=f"agent1-registration:{grievance_id}",
            )
            db.add(execution)
            db.flush()
            expected, review_reason = _expected_department(grievance, db)
            if expected is None:
                assignment = Agent6Assignment(
                    grievance_id=grievance_id,
                    department=grievance.department,
                    officer_id=None,
                    status="REVIEW_REQUIRED",
                    method="AGENT1_CATEGORY",
                    reason=review_reason,
                )
                db.add(assignment)
                execution.status = "PARTIALLY_SUCCEEDED"
                execution.error_code = "ASSIGNMENT_REVIEW_REQUIRED"
                result = {
                    "grievance_id": grievance_id,
                    "department": grievance.department,
                    "assignment_status": "REVIEW_REQUIRED",
                    "reason": review_reason,
                }
            else:
                assignment = Agent6Assignment(
                    grievance_id=grievance_id,
                    department=expected,
                    officer_id=None,
                    status="DEPARTMENT_ASSIGNED",
                    method="AGENT1_CATEGORY",
                    reason="Department verified against Agent 2 category mapping.",
                )
                db.add(assignment)
                grievance.department = expected
                can_auto_assign = bool(
                    decision
                    and decision.decision == "AUTO_PROCESS_ELIGIBLE"
                    and decision.sensitive is False
                    and decision.identity_hiding is False
                )
                chosen = _eligible_officers(expected, grievance, db)[0] if can_auto_assign and _eligible_officers(expected, grievance, db) else None
                if chosen:
                    assignment.officer_id = chosen.id
                    assignment.status = "ASSIGNED"
                    assignment.reason = "Eligible active officer selected using current assignment workload."
                elif can_auto_assign:
                    assignment.status = "OFFICER_PENDING"
                    assignment.reason = "No active officer is configured for the responsible department."
                else:
                    assignment.status = "OFFICER_PENDING"
                    assignment.reason = "Agent 2 requires human review; automatic officer assignment was not performed."
                _append_history(
                    db,
                    grievance,
                    assignment,
                    method="AGENT1_CATEGORY",
                    reason=assignment.reason,
                    actor_id=None,
                    actor_type="system",
                    execution_id=execution_id,
                )
                result = {
                    "grievance_id": grievance_id,
                    "department": expected,
                    "assignment_status": assignment.status,
                    "assigned_officer_id": assignment.officer_id,
                }
                queue_event(
                    db,
                    grievance,
                    "grievance.department_assigned",
                    f"agent1-department:{grievance_id}",
                    channels=("webhook", "email", "whatsapp"),
                    metadata={
                        "execution_id": execution_id,
                        "officer_assigned": bool(assignment.officer_id),
                    },
                )
                if assignment.officer_id:
                    queue_event(
                        db,
                        grievance,
                        "grievance.officer_assigned",
                        f"agent1-officer:{grievance_id}",
                        channels=("webhook", "email", "whatsapp"),
                        metadata={"execution_id": execution_id, "officer_assigned": True},
                    )
                elif assignment.status == "OFFICER_PENDING":
                    queue_event(
                        db,
                        grievance,
                        "assignment.review_required",
                        f"agent1-assignment-review:{grievance_id}",
                        channels=("webhook", "email"),
                        metadata={
                            "execution_id": execution_id,
                            "assignment_reason_code": "NO_ELIGIBLE_OFFICER",
                            "target_kind": "department_supervisors",
                        },
                    )
                execution.status = (
                    "SUCCEEDED" if assignment.officer_id else "PARTIALLY_SUCCEEDED"
                )
            queue_event(
                db,
                grievance,
                "grievance.registered",
                f"agent1-registered:{grievance_id}",
                channels=("webhook", "email", "whatsapp"),
                metadata={"execution_id": execution_id},
            )
            execution.result_json = result
            execution.completed_at = datetime.utcnow()
            db.flush()
            return result
    except Exception:
        db.rollback()
        raise
