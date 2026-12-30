import csv
import json
import logging
import os
from urllib.request import Request, urlopen
from pathlib import Path
from typing import Any
from pydantic import BaseModel


PROJECT_ROOT = Path(__file__).resolve().parents[4]
LOGGER = logging.getLogger(__name__)


class LLMExtraction(BaseModel):
    category_id: str | None = None
    category_name: str | None = None
    subcategory: str | None = None
    location_details: dict[str, str] = {}
    duration_days: int | None = None
    problem_duration: str | None = None
    impact: str | None = None
    urgency_indicators: list[str] = []
    answers: dict[str, Any] = {}
    confidence: float = 0.0


class ConversationalIntakeAgent:
    """
    Policy-driven foundation for multilingual grievance intake.

    LLM-based complaint understanding will be integrated separately.
    This component handles category lookup and reliable field validation.
    """

    def __init__(self, policy_version: str = "V4"):
        self.policy_version = policy_version
        self.policy_dir = (
            PROJECT_ROOT / "datasets" / "V1"
            if policy_version == "V1"
            else PROJECT_ROOT / "datasets" / "HackFusion_Policy_Updates" / policy_version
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

    def parse_answer(self, definition: dict, raw: str) -> tuple[Any, str | None]:
        field_type = definition["type"]
        constraint = definition.get("constraint", "")
        text = raw.strip()

        if field_type == "text":
            if not text:
                return None, "Please provide a non-empty text answer."
            return text, None

        if field_type == "integer":
            try:
                value = int(text)
            except ValueError:
                return None, "Please provide a whole number."
            if not self._validate_value(definition, value):
                minimum, maximum = constraint.split("..")
                return None, f"Please provide a number from {minimum} to {maximum}."
            return value, None

        if field_type == "boolean":
            normalized = text.lower()
            truthy = {"true", "yes", "y", "1", "हाँ", "हां", "होय"}
            falsy = {"false", "no", "n", "0", "नहीं", "नाही"}
            if normalized in truthy:
                return True, None
            if normalized in falsy:
                return False, None
            return None, "Please answer Yes or No."

        if field_type == "enum":
            allowed = constraint.split("|")
            if text not in allowed:
                return None, "Please choose one of: " + ", ".join(allowed)
            return text, None

        return None, "This field type is not supported."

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
        answers: dict,
        extracted: dict | None = None
    ) -> dict:
        if not complaint.strip():
            raise ValueError("Complaint cannot be empty.")

        category = self.get_category(category_id)
        validation = self.validate_answers(category_id, answers)

        extracted = extracted or {}
        return {
            "original_complaint": complaint,
            "language": language,
            "category_id": category_id,
            "category": category["category"],
            "subcategory": category["subcategory"],
            "location": location,
            "location_details": extracted.get("location_details", {}),
            "duration_days": extracted.get("duration_days"),
            "problem_duration": extracted.get("problem_duration"),
            "impact": answers.get("impact"),
            "urgency_indicators": extracted.get("urgency_indicators", []),
            "answers": answers,
            "policy_version": self.policy_version,
            "intake_complete": validation["valid"],
            "citizen_confirmation_required": True,
            "missing_fields": validation["missing_fields"],
            "invalid_fields": validation["invalid_fields"],
            "follow_up_questions": validation["follow_up_questions"]
        }

    def extract_with_llm(self, complaint: str, language: str) -> dict | None:
        api_url = os.getenv("LLM_API_URL", "").strip()
        api_key = os.getenv("LLM_API_KEY", "").strip()
        model = os.getenv("LLM_MODEL", "").strip()
        if not api_url or not api_key or not model:
            return None
        category_list = [
            {"category_id": c["category_id"], "category": c["category"], "subcategory": c["subcategory"]}
            for c in self.categories
        ]
        prompt = (
            "Extract complaint information as JSON only. Use category_id only from the supplied category master. "
            "Never invent category IDs. If uncertain, use null. "
            f"Language={language}. Category master={json.dumps(category_list, ensure_ascii=False)}. "
            f"Complaint={complaint}"
        )
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": "Return valid JSON only."}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        request = Request(api_url, data=json.dumps(payload).encode(), headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=20) as response:
                data = json.loads(response.read().decode())
            content = data["choices"][0]["message"]["content"]
            parsed = LLMExtraction.model_validate_json(content)
            if parsed.category_id and parsed.category_id not in {c["category_id"] for c in self.categories}:
                parsed.category_id = None
            return parsed.model_dump()
        except Exception as exc:
            LOGGER.warning("Optional LLM extraction failed; using deterministic fallback: %s", exc)
            return None
