import csv
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[4]


class ConversationalIntakeAgent:
    """
    Policy-driven foundation for multilingual grievance intake.

    LLM-based complaint understanding will be integrated separately.
    This component handles category lookup and reliable field validation.
    """

    def __init__(self, policy_version: str = "V4"):
        self.policy_version = policy_version
        self.policy_dir = (
            PROJECT_ROOT
            / "datasets"
            / "HackFusion_Policy_Updates"
            / policy_version
        )

        self.categories = self._load_csv(
            self.policy_dir / "grievance_category_master.csv"
        )

        fields_file = self.policy_dir / "fields.csv"
        self.fields = (
            self._load_csv(fields_file)
            if fields_file.exists()
            else {}
        )

    @staticmethod
    def _load_csv(path: Path) -> dict:
        if not path.exists():
            raise FileNotFoundError(f"Policy file not found: {path}")

        with path.open("r", encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))

        if not rows:
            raise ValueError(f"Policy file is empty: {path}")

        return rows

    def get_category(self, category_id: str) -> dict:
        for category in self.categories:
            if category["category_id"] == category_id:
                return category

        raise ValueError(f"Unknown category ID: {category_id}")

    def get_required_fields(self, category_id: str) -> list:
        category = self.get_category(category_id)

        required = category.get("required_fields", "").strip()

        if not required:
            return []

        return [field.strip() for field in required.split("|") if field.strip()]

    def get_follow_up_questions(self, category_id: str) -> list:
        required = self.get_required_fields(category_id)
        questions = []

        for field_id in required:
            definition = next(
                (f for f in self.fields if f["field_id"] == field_id),
                None
            )

            if definition is None:
                raise ValueError(
                    f"Required field '{field_id}' has no definition."
                )

            questions.append({
                "field_id": field_id,
                "question": definition["prompt"],
                "type": definition["type"],
                "constraint": definition.get("constraint", "")
            })

        return questions

    def _validate_value(self, definition: dict, value: Any) -> bool:
        field_type = definition["type"]
        constraint = definition.get("constraint", "")

        if field_type == "text":
            return isinstance(value, str) and bool(value.strip())

        if field_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                return False

            minimum, maximum = map(int, constraint.split(".."))
            return minimum <= value <= maximum

        if field_type == "boolean":
            return isinstance(value, bool)

        if field_type == "enum":
            allowed = constraint.split("|")
            return isinstance(value, str) and value in allowed

        return False

    def validate_answers(
        self,
        category_id: str,
        answers: dict
    ) -> dict:
        required_fields = self.get_required_fields(category_id)

        missing = []
        invalid = []

        for field_id in required_fields:
            definition = next(
                (f for f in self.fields if f["field_id"] == field_id),
                None
            )

            if definition is None:
                raise ValueError(
                    f"Field definition missing for {field_id}"
                )

            if field_id not in answers:
                missing.append(field_id)
                continue

            if not self._validate_value(definition, answers[field_id]):
                invalid.append(field_id)

        return {
            "valid": not missing and not invalid,
            "missing_fields": missing,
            "invalid_fields": invalid,
            "follow_up_questions": [
                question
                for question in self.get_follow_up_questions(category_id)
                if question["field_id"] in missing + invalid
            ]
        }

    def create_draft(
        self,
        complaint: str,
        language: str,
        category_id: str,
        location: str,
        answers: dict
    ) -> dict:
        if not complaint.strip():
            raise ValueError("Complaint cannot be empty.")

        category = self.get_category(category_id)
        validation = self.validate_answers(category_id, answers)

        return {
            "original_complaint": complaint,
            "language": language,
            "category_id": category_id,
            "category": category["category"],
            "subcategory": category["subcategory"],
            "location": location,
            "answers": answers,
            "policy_version": self.policy_version,
            "intake_complete": validation["valid"],
            "citizen_confirmation_required": True,
            "missing_fields": validation["missing_fields"],
            "invalid_fields": validation["invalid_fields"],
            "follow_up_questions": validation["follow_up_questions"]
        }
