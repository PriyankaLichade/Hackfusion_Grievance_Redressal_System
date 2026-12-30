import json
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.decision_engine import selected_provider
from app.agents.intake.agent import ConversationalIntakeAgent


def main() -> None:
    provider, model = selected_provider()
    agent = ConversationalIntakeAgent("V4")
    sensitive = sum(1 for c in agent.categories if c.get("sensitive", "").strip().lower() == "true")
    identity_hiding = sum(1 for c in agent.categories if c.get("identity_hiding", "").strip().lower() == "true")
    auto_allowed = sum(1 for c in agent.categories if c.get("auto_resolution_allowed", "").strip().lower() == "true")
    report = {
        "provider": provider,
        "model": model,
        "dataset_used": "Unavailable",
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
        "category_confidence_threshold": os.getenv("GRIEVANCE_CONFIDENCE_THRESHOLD", "0.85"),
        "readiness_threshold": os.getenv("GRIEVANCE_READINESS_THRESHOLD", "85"),
        "human_review_referral_rate": None,
        "false_automated_eligibility_rate": None,
        "current_policy_categories": len(agent.categories),
        "sensitive_categories": sensitive,
        "identity_hiding_categories": identity_hiding,
        "auto_resolution_allowed_categories": auto_allowed,
        "evaluation_status": "No labelled grievance dataset is available. Measured accuracy, calibration and false-eligibility rates are unavailable.",
        "no_fake_metrics": True,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
