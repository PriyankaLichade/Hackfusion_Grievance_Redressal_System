import unittest
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.decision_engine import (
    SensitiveGrievanceClosureProhibited,
    assert_sensitive_closure_prohibited,
    evaluate_grievance,
)


def structured(intake_complete=True):
    return {
        "original_complaint": "test complaint",
        "category_id": "C004",
        "answers": {"impact": "street", "landmark": "market"},
        "extracted": {
            "complaint_description": "test complaint",
            "location_details": {"area": "Shivaji Nagar", "district": "Pune"},
            "urgency_indicators": [],
        },
        "missing_fields": [] if intake_complete else ["landmark"],
        "summary": {
            "intake_complete": intake_complete,
            "answers": {"impact": "street", "landmark": "market"},
        },
    }


class Agent2DecisionTests(unittest.TestCase):
    def test_c004_sufficient_data_is_auto_process_eligible(self):
        decision = evaluate_grievance("C004", "V4", structured(True))
        self.assertEqual(decision.decision, "AUTO_PROCESS_ELIGIBLE")
        self.assertTrue(decision.automated_processing_eligible)
        self.assertFalse(decision.human_review_required)
        self.assertFalse(decision.auto_close_allowed)
        self.assertEqual(decision.readiness_score, 100)
        self.assertIsNone(decision.category_confidence)
        self.assertFalse(decision.confidence_calibrated)

    def test_sensitive_c005_requires_human_review(self):
        decision = evaluate_grievance("C005", "V4", structured(True))
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertTrue(decision.human_review_required)
        self.assertFalse(decision.automated_processing_eligible)
        self.assertFalse(decision.auto_close_allowed)
        self.assertTrue(decision.sensitive)
        self.assertIn("SENSITIVE_ABSOLUTE_PRIORITY", decision.reason_codes)

    def test_identity_hiding_c014_requires_human_review(self):
        decision = evaluate_grievance("C014", "V4", structured(True))
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertTrue(decision.identity_hiding)
        self.assertIn("IDENTITY_HIDING_HUMAN_REVIEW", decision.reason_codes)

    def test_auto_resolution_allowed_false_requires_human_review(self):
        decision = evaluate_grievance("C027", "V4", structured(True))
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertFalse(decision.auto_resolution_allowed)
        self.assertIn("NO_APPROVED_AUTOMATED_ACTION", decision.reason_codes)

    def test_unknown_category_is_policy_review(self):
        decision = evaluate_grievance("C999", "V4", structured(True))
        self.assertEqual(decision.decision, "POLICY_REVIEW_REQUIRED")
        self.assertTrue(decision.human_review_required)
        self.assertFalse(decision.automated_processing_eligible)
        self.assertIn("UNKNOWN_POLICY_DATA", decision.reason_codes)

    def test_missing_required_field_requires_human_review(self):
        decision = evaluate_grievance("C004", "V4", structured(False))
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertFalse(decision.required_fields_complete)
        self.assertIn("REQUIRED_FIELDS_INCOMPLETE", decision.reason_codes)

    def test_sensitive_closure_invariant_raises(self):
        with self.assertRaises(SensitiveGrievanceClosureProhibited):
            assert_sensitive_closure_prohibited({"sensitive": True})

    def test_non_sensitive_closure_invariant_does_not_raise(self):
        assert_sensitive_closure_prohibited({"sensitive": False})

    def test_auto_close_is_always_false(self):
        decision = evaluate_grievance("C004", "V4", structured(True))
        self.assertFalse(decision.auto_close_allowed)

    def test_category_confidence_is_not_fabricated(self):
        decision = evaluate_grievance("C004", "V4", structured(True))
        self.assertIsNone(decision.category_confidence)
        self.assertFalse(decision.confidence_calibrated)

    def test_readiness_is_rule_based_and_transparent(self):
        decision = evaluate_grievance("C004", "V4", structured(True))
        self.assertEqual(decision.readiness_score_type, "rule_based")
        self.assertEqual(decision.readiness_score, 100)
        self.assertEqual(decision.evaluation["readiness_score_type"], "rule_based")

    def test_case_memory_evidence_does_not_override_policy(self):
        unavailable = {
            "status": "unavailable",
            "evidence": [],
            "message": "Case memory unavailable.",
        }
        decision = evaluate_grievance(
            "C005",
            "V4",
            structured(True),
            case_memory=unavailable,
        )
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertTrue(decision.sensitive)
        self.assertEqual(decision.evaluation["case_memory"]["status"], "unavailable")
        self.assertFalse(decision.evaluation["case_memory"]["available"])

    def test_case_memory_evidence_does_not_make_sensitive_auto_eligible(self):
        evidence = {
            "status": "success",
            "retrieved_count": 5,
            "evidence": [{"case_id": "GRV-00001", "resolution": "demo"}],
        }
        decision = evaluate_grievance(
            "C005",
            "V4",
            structured(True),
            case_memory=evidence,
        )
        self.assertEqual(decision.decision, "HUMAN_REVIEW_REQUIRED")
        self.assertTrue(decision.sensitive)
        self.assertFalse(decision.automated_processing_eligible)


if __name__ == "__main__":
    unittest.main()
