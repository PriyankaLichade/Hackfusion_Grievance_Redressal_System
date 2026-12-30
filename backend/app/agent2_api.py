import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agents.decision_engine import evaluate_grievance, selected_provider
from app.agents.case_memory.service import CaseMemoryService
from app.agents.intake.agent import ConversationalIntakeAgent
from app.auth import current_identity, get_db
from app.models.grievance import AgentDecision, Grievance


router = APIRouter(prefix="/agent2", tags=["agent2"])


def _decision_dict(row: AgentDecision) -> dict:
    return {
        "grievance_id": row.grievance_id,
        "policy_version": row.policy_version,
        "category_id": row.category_id,
        "decision": row.decision,
        "human_review_required": row.human_review_required,
        "automated_processing_eligible": row.automated_processing_eligible,
        "auto_close_allowed": row.auto_close_allowed,
        "category_confidence": row.category_confidence,
        "confidence_calibrated": row.confidence_calibrated,
        "readiness_score": row.readiness_score,
        "readiness_score_type": row.readiness_score_type,
        "required_fields_complete": row.required_fields_complete,
        "field_validation_passed": row.field_validation_passed,
        "unresolved_ambiguity": row.unresolved_ambiguity,
        "sensitive": row.sensitive,
        "identity_hiding": row.identity_hiding,
        "auto_resolution_allowed": row.auto_resolution_allowed,
        "approved_action": row.approved_action,
        "policy_flags": row.policy_flags_json,
        "evaluation": row.evaluation_json,
        "reason_codes": row.reason_codes_json,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "case_memory": row.evaluation_json.get("case_memory", {}) if row.evaluation_json else {},
    }


def _owned_grievance(grievance_id: str, identity: tuple[str, str], db: Session) -> Grievance:
    subject, role = identity
    query = db.query(Grievance).filter(Grievance.grievance_id == grievance_id)
    if role == "citizen":
        query = query.filter(Grievance.citizen_id == subject)
    grievance = query.first()
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    return grievance


@router.post("/evaluate/{grievance_id}")
def evaluate(grievance_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    grievance = _owned_grievance(grievance_id, identity, db)
    existing = db.query(AgentDecision).filter(AgentDecision.grievance_id == grievance_id).first()
    if existing:
        return _decision_dict(existing)
    case_memory = CaseMemoryService(db).retrieve(grievance.original_complaint, top_k=5)
    decision = evaluate_grievance(
        grievance.category_id,
        grievance.policy_version,
        grievance.structured_json,
        case_memory=case_memory,
    )
    row = AgentDecision(
        grievance_id=grievance_id,
        policy_version=decision.policy_version,
        category_id=decision.category_id,
        decision=decision.decision,
        human_review_required=decision.human_review_required,
        automated_processing_eligible=decision.automated_processing_eligible,
        auto_close_allowed=decision.auto_close_allowed,
        category_confidence=decision.category_confidence,
        confidence_calibrated=decision.confidence_calibrated,
        readiness_score=decision.readiness_score,
        readiness_score_type=decision.readiness_score_type,
        required_fields_complete=decision.required_fields_complete,
        field_validation_passed=decision.field_validation_passed,
        unresolved_ambiguity=decision.unresolved_ambiguity,
        sensitive=decision.sensitive,
        identity_hiding=decision.identity_hiding,
        auto_resolution_allowed=decision.auto_resolution_allowed,
        approved_action=decision.approved_action,
        policy_flags_json=decision.policy_flags,
        evaluation_json=decision.evaluation,
        reason_codes_json=decision.reason_codes,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _decision_dict(row)


@router.get("/decision/{grievance_id}")
def decision(grievance_id: str, identity=Depends(current_identity), db: Session = Depends(get_db)):
    _owned_grievance(grievance_id, identity, db)
    row = db.query(AgentDecision).filter(AgentDecision.grievance_id == grievance_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Agent 2 decision not available.")
    return _decision_dict(row)


@router.get("/evaluation-report")
def evaluation_report(identity=Depends(current_identity), db: Session = Depends(get_db)):
    subject, role = identity
    if role != "officer":
        raise HTTPException(status_code=403, detail="Officer access required.")
    provider, model = selected_provider()
    agent = ConversationalIntakeAgent("V4")
    sensitive = sum(1 for c in agent.categories if c.get("sensitive", "").strip().lower() == "true")
    identity_hiding = sum(1 for c in agent.categories if c.get("identity_hiding", "").strip().lower() == "true")
    auto_allowed = sum(1 for c in agent.categories if c.get("auto_resolution_allowed", "").strip().lower() == "true")
    return {
        "generated_at": datetime.utcnow().isoformat(),
        "provider": provider,
        "model": model,
        "configuration": {
            "generic_llm_configured": bool(os.getenv("LLM_API_URL") and os.getenv("LLM_API_KEY") and os.getenv("LLM_MODEL")),
            "gemini_configured": bool(os.getenv("GEMINI_API_KEY") and os.getenv("GEMINI_MODEL")),
            "category_confidence_threshold": os.getenv("GRIEVANCE_CONFIDENCE_THRESHOLD", "0.85"),
            "readiness_threshold": os.getenv("GRIEVANCE_READINESS_THRESHOLD", "85"),
        },
        "labelled_dataset": "Unavailable",
        "evaluated_complaints": 0,
        "correct_category_predictions": None,
        "incorrect_category_predictions": None,
        "classification_accuracy": None,
        "precision": None,
        "recall": None,
        "f1_score": None,
        "calibration_metrics": None,
        "calibration_status": "not_established",
        "threshold_status": "provisional_heuristic",
        "human_review_referral_rate": None,
        "false_automated_eligibility_rate": None,
        "current_policy_categories": len(agent.categories),
        "sensitive_categories": sensitive,
        "identity_hiding_categories": identity_hiding,
        "auto_resolution_allowed_categories": auto_allowed,
        "rule_based_readiness": {
            "category_master_match": 40,
            "required_fields_complete": 25,
            "field_validation_passed": 20,
            "no_unresolved_ambiguity": 15,
            "mandatory_conditions_cannot_be_compensated": True,
        },
        "decision_matrix": {
            "sensitive_true": "HUMAN_REVIEW_REQUIRED",
            "identity_hiding_true": "HUMAN_REVIEW_REQUIRED",
            "unknown_policy": "POLICY_REVIEW_REQUIRED",
            "missing_required": "HUMAN_REVIEW_REQUIRED",
            "insufficient_readiness": "HUMAN_REVIEW_REQUIRED",
            "approved_action_no": "HUMAN_REVIEW_REQUIRED",
            "all_conditions_yes": "AUTO_PROCESS_ELIGIBLE",
        },
        "sensitive_invariant": "Sensitive grievances cannot be automatically closed.",
        "no_fake_metrics": True,
        "evaluation_status": "No labelled grievance dataset is available. Calibration and measured accuracy are not established.",
        "case_memory_evaluation": {
            "model": "intfloat/multilingual-e5-base",
            "embedding_dimension": 768,
            "embedding_version": "e5-base-v1",
            "preliminary_18_query_results": {
                "overall_hit_at_1": 0.8889,
                "overall_hit_at_3": 0.9444,
                "overall_hit_at_5": 0.9444,
                "mrr": 0.9167,
                "english_hit_at_1": 1.0,
                "hindi_hit_at_1": 1.0,
                "marathi_hit_at_1": 0.6667,
                "sample_size": 18,
                "category_level_only": True,
                "not_production_accuracy": True,
            },
            "marathi_streetlight_query_rank": 72,
            "status": "Preliminary category-level evaluation only.",
        },
    }
