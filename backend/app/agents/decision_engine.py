import json
import os
from typing import Any
from urllib.request import Request, urlopen

from pydantic import BaseModel

from app.agents.intake.agent import ConversationalIntakeAgent


class SensitiveGrievanceClosureProhibited(Exception):
    pass


class GeminiCategoryResponse(BaseModel):
    predicted_category_id: str | None = None
    alternative_category_ids: list[str] = []
    reasoning_summary: str = ""
    ambiguity_detected: bool = True
    supporting_evidence: list[str] = []


class DecisionEvaluation(BaseModel):
    decision: str
    human_review_required: bool
    automated_processing_eligible: bool
    auto_close_allowed: bool = False
    category_confidence: float | None = None
    confidence_calibrated: bool = False
    readiness_score: int
    readiness_score_type: str = "rule_based"
    required_fields_complete: bool
    field_validation_passed: bool
    unresolved_ambiguity: bool
    category_to_master_match: bool
    information_extraction_reliability: str
    field_status: dict[str, str]
    sensitive: bool | None
    identity_hiding: bool | None
    auto_resolution_allowed: bool | None
    approved_action: str | None
    policy_version: str
    category_id: str | None
    policy_flags: dict[str, Any]
    evaluation: dict[str, Any]
    reason_codes: list[str]


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "true":
            return True
        if normalized == "false":
            return False
    return None


def _threshold(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def selected_provider() -> tuple[str, str]:
    if os.getenv("LLM_API_URL") and os.getenv("LLM_API_KEY") and os.getenv("LLM_MODEL"):
        return "OpenAI-compatible", os.getenv("LLM_MODEL", "")
    if os.getenv("GEMINI_API_KEY") and os.getenv("GEMINI_MODEL"):
        return "Gemini", os.getenv("GEMINI_MODEL", "")
    return "None configured", "None"


def classify_category_with_llm(complaint: str, category_master: list[dict]) -> GeminiCategoryResponse | None:
    provider, model = selected_provider()
    if provider == "None configured":
        return None
    category_list = [
        {"category_id": c["category_id"], "category": c["category"], "subcategory": c["subcategory"]}
        for c in category_master
    ]
    prompt = (
        "Classify the complaint against the supplied category master. "
        "Use only category IDs from the master. Return JSON only. "
        f"Complaint={complaint}. Category master={json.dumps(category_list, ensure_ascii=False)}"
    )
    if provider == "Gemini":
        api_url = os.getenv("GEMINI_API_URL") or (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            f"?key={os.getenv('GEMINI_API_KEY')}"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
        }
        request = Request(api_url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
    else:
        api_url = os.getenv("LLM_API_URL", "")
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": "Return valid JSON only."}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        request = Request(api_url, data=json.dumps(payload).encode(), headers={"Authorization": f"Bearer {os.getenv('LLM_API_KEY')}", "Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode())
        if provider == "Gemini":
            content = data["candidates"][0]["content"]["parts"][0]["text"]
        else:
            content = data["choices"][0]["message"]["content"]
        parsed = GeminiCategoryResponse.model_validate_json(content)
        valid_ids = {c["category_id"] for c in category_master}
        if parsed.predicted_category_id not in valid_ids:
            parsed.predicted_category_id = None
        parsed.alternative_category_ids = [x for x in parsed.alternative_category_ids if x in valid_ids]
        return parsed
    except Exception:
        return None


def assert_sensitive_closure_prohibited(policy: dict) -> None:
    if policy.get("sensitive") is True:
        raise SensitiveGrievanceClosureProhibited(
            "Sensitive grievances cannot be automatically closed."
        )


def _field_status(structured: dict) -> tuple[dict[str, str], str]:
    extracted = structured.get("extracted", {})
    answers = structured.get("answers", {})
    location = extracted.get("location_details", {})
    missing = structured.get("missing_fields", [])
    status: dict[str, str] = {}
    for key in answers:
        status[key] = "EXPLICITLY_PROVIDED"
    for key in location:
        status[f"location.{key}"] = "INFERRED"
    for key in missing:
        status[key] = "NEEDS_CLARIFICATION"
    if missing:
        return status, "NEEDS_CLARIFICATION"
    if status:
        return status, "EXPLICITLY_PROVIDED"
    return status, "NEEDS_CLARIFICATION"


def evaluate_grievance(
    category_id: str | None,
    policy_version: str,
    structured: dict,
    category_confidence: float | None = None,
    confidence_calibrated: bool = False,
    case_memory: dict | None = None,
) -> DecisionEvaluation:
    reason_codes: list[str] = []
    policy_flags: dict[str, Any] = {}
    category_to_master_match = False
    sensitive = None
    identity_hiding = None
    auto_resolution_allowed = None
    approved_action = None
    category = None
    try:
        agent = ConversationalIntakeAgent(policy_version)
        category = agent.get_category(category_id) if category_id else None
        category_to_master_match = category is not None
        if category:
            sensitive = _bool(category.get("sensitive"))
            identity_hiding = _bool(category.get("identity_hiding"))
            auto_resolution_allowed = _bool(category.get("auto_resolution_allowed"))
            policy_flags = {
                "sensitive": sensitive,
                "identity_hiding": identity_hiding,
                "auto_resolution_allowed": auto_resolution_allowed,
                "policy_note": category.get("policy_note"),
            }
            if auto_resolution_allowed is True:
                approved_action = "AUTO_RESOLUTION_ALLOWED"
    except Exception:
        category_to_master_match = False
        reason_codes.append("POLICY_VERSION_OR_CATEGORY_UNAVAILABLE")

    summary = structured.get("summary", {})
    required_fields_complete = bool(summary.get("intake_complete", False))
    field_validation_passed = bool(summary.get("intake_complete", False))
    unresolved_ambiguity = bool(
        structured.get("clarification_required")
        or structured.get("pending_clarification")
        or not category_to_master_match
    )
    field_status, extraction_reliability = _field_status(structured)

    readiness = 0
    if category_to_master_match:
        readiness += 40
    if required_fields_complete:
        readiness += 25
    if field_validation_passed:
        readiness += 20
    if not unresolved_ambiguity:
        readiness += 15
    readiness_threshold = int(_threshold("GRIEVANCE_READINESS_THRESHOLD", 85))
    category_threshold = _threshold("GRIEVANCE_CONFIDENCE_THRESHOLD", 0.85)

    policy_unknown = (
        category is None
        or sensitive is None
        or identity_hiding is None
        or auto_resolution_allowed is None
    )
    if policy_unknown:
        decision = "POLICY_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("UNKNOWN_POLICY_DATA")
    elif sensitive is True:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("SENSITIVE_ABSOLUTE_PRIORITY")
    elif identity_hiding is True:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("IDENTITY_HIDING_HUMAN_REVIEW")
    elif not required_fields_complete:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("REQUIRED_FIELDS_INCOMPLETE")
    elif not field_validation_passed:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("FIELD_VALIDATION_FAILED")
    elif unresolved_ambiguity:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("UNRESOLVED_AMBIGUITY")
    elif readiness < readiness_threshold:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("READINESS_BELOW_THRESHOLD")
    elif auto_resolution_allowed is not True or approved_action is None:
        decision = "HUMAN_REVIEW_REQUIRED"
        human_review = True
        automated = False
        reason_codes.append("NO_APPROVED_AUTOMATED_ACTION")
    else:
        decision = "AUTO_PROCESS_ELIGIBLE"
        human_review = False
        automated = True
        reason_codes.append("AUTO_PROCESSING_ELIGIBLE")

    if category_confidence is not None and confidence_calibrated:
        if category_confidence < category_threshold:
            decision = "HUMAN_REVIEW_REQUIRED"
            human_review = True
            automated = False
            reason_codes.append("CATEGORY_CONFIDENCE_BELOW_THRESHOLD")

    evaluation = {
        "category_confidence": category_confidence,
        "confidence_calibrated": confidence_calibrated,
        "category_confidence_threshold": category_threshold,
        "readiness_threshold": readiness_threshold,
        "readiness_score": readiness,
        "readiness_score_type": "rule_based",
        "readiness_score_type": "rule_based",
        "category_to_master_match": category_to_master_match,
        "required_fields_complete": required_fields_complete,
        "field_validation_passed": field_validation_passed,
        "unresolved_ambiguity": unresolved_ambiguity,
        "information_extraction_reliability": extraction_reliability,
        "field_status": field_status,
        "provider": selected_provider()[0],
        "model": selected_provider()[1],
        "calibration_status": "not_established",
        "case_memory": {
            "available": bool(case_memory and case_memory.get("status") == "success"),
            "status": case_memory.get("status") if case_memory else "not_requested",
            "retrieved_count": case_memory.get("retrieved_count", 0) if case_memory else 0,
            "model": case_memory.get("model") if case_memory else None,
            "embedding_version": case_memory.get("embedding_version") if case_memory else None,
            "failure_message": case_memory.get("message") if case_memory and case_memory.get("status") == "unavailable" else None,
            "evidence": case_memory.get("evidence", []) if case_memory else [],
            "decision_authority": False,
            "similarity_is_probability": False,
        },
    }
    return DecisionEvaluation(
        decision=decision,
        human_review_required=human_review,
        automated_processing_eligible=automated,
        auto_close_allowed=False,
        category_confidence=category_confidence,
        confidence_calibrated=confidence_calibrated,
        readiness_score=readiness,
        readiness_score_type="rule_based",
        required_fields_complete=required_fields_complete,
        field_validation_passed=field_validation_passed,
        unresolved_ambiguity=unresolved_ambiguity,
        category_to_master_match=category_to_master_match,
        information_extraction_reliability=extraction_reliability,
        field_status=field_status,
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        auto_resolution_allowed=auto_resolution_allowed,
        approved_action=approved_action,
        policy_version=policy_version,
        category_id=category_id,
        policy_flags=policy_flags,
        evaluation=evaluation,
        reason_codes=list(dict.fromkeys(reason_codes)),
    )
