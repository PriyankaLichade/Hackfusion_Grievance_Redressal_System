import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.case_memory.service import EMBEDDING_VERSION, MODEL_NAME, encode_query_embeddings
from app.agents.incident_detection.service import CaseProfile, compare_factor_scores


DATASET = BACKEND_ROOT / "datasets" / "agent4_incident_pairs.json"
BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _profile(pair, side, timestamp):
    coordinates = pair.get(f"coordinates_{side}")
    return CaseProfile(
        complaint=pair[f"complaint_{side}"],
        category_id=pair.get(f"category_id" if side == "a" else "category_b", pair.get("category_id")),
        category=pair.get(f"category_name" if side == "a" else "category_name_b", pair.get("category")),
        subcategory=pair.get(f"subcategory_{side}", pair.get("subcategory")),
        department=pair.get(f"department_{side}", pair.get("department")),
        location=pair.get(f"location_{side}", pair.get("location")),
        location_details=pair.get(f"details_{side}", {}),
        latitude=coordinates[0] if coordinates else None,
        longitude=coordinates[1] if coordinates else None,
        created_at=timestamp,
    )


def _rates(actual, predicted):
    tp = sum(a and p for a, p in zip(actual, predicted))
    fp = sum((not a) and p for a, p in zip(actual, predicted))
    fn = sum(a and (not p) for a, p in zip(actual, predicted))
    tn = sum((not a) and (not p) for a, p in zip(actual, predicted))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(2 * precision * recall / (precision + recall), 4)
        if precision + recall
        else 0.0,
        "false_positive_rate": round(fp / (fp + tn), 4) if fp + tn else 0.0,
        "false_negative_rate": round(fn / (fn + tp), 4) if fn + tp else 0.0,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
    }


def main():
    pairs = json.loads(DATASET.read_text(encoding="utf-8"))
    texts = [text for pair in pairs for text in (pair["complaint_a"], pair["complaint_b"])]
    vectors = encode_query_embeddings(texts)
    evaluations = []
    by_language = {}
    for index, pair in enumerate(pairs):
        first_time = BASE_TIME + timedelta(days=pair.get("days_apart", 0))
        second_time = BASE_TIME
        resolved_at = None
        if pair.get("incident_status") in {"RESOLVED", "CLOSED"}:
            resolved_at = first_time - timedelta(
                days=pair.get("resolved_before_new_days", 1)
            )
        profile_a = _profile(pair, "a", first_time)
        profile_b = _profile(pair, "b", second_time)
        incident = SimpleNamespace(
            incident_status=pair.get("incident_status", "OPEN"),
            last_reported_at=second_time,
            resolved_at=resolved_at,
        )
        similarity = float(np.dot(vectors[index * 2], vectors[index * 2 + 1]))
        scores = compare_factor_scores(profile_a, profile_b, similarity, incident)
        actual = bool(pair["label"])
        detected = scores["classification"] != "LOW"
        automatic = bool(scores["automatic_grouping_allowed"])
        evaluations.append({
            "id": pair["id"],
            "language": pair["language"],
            "label": int(actual),
            "candidate_detected": detected,
            "automatic_grouping_allowed": automatic,
            "classification": scores["classification"],
            "factors": {
                "semantic": scores["semantic_score"],
                "geographic": scores["geographic_score"],
                "temporal": scores["temporal_score"],
                "category": scores["category_compatibility_score"],
            },
            "compatibility": {
                "geographic": scores["geographic_compatible"],
                "temporal": scores["temporal_compatible"],
                "category": scores["category_compatible"],
                "department": scores["department_compatible"],
            },
            "reasons": scores["reasons"],
        })
        language_group = by_language.setdefault(pair["language"], {"actual": [], "predicted": []})
        language_group["actual"].append(actual)
        language_group["predicted"].append(detected)

    actual = [bool(pair["label"]) for pair in pairs]
    candidate_predictions = [item["candidate_detected"] for item in evaluations]
    auto_predictions = [item["automatic_grouping_allowed"] for item in evaluations]
    report = {
        "model": MODEL_NAME,
        "embedding_version": EMBEDDING_VERSION,
        "sample_count": len(pairs),
        "dataset": str(DATASET.relative_to(BACKEND_ROOT)),
        "limitations": [
            "Small synthetic pairwise dataset; results are not production accuracy.",
            "Candidate precision/recall includes MEDIUM cases sent for officer review.",
            "Automatic grouping metrics measure the conservative HIGH-only path.",
            "Pairwise metrics do not establish transitive or full-cluster quality.",
            "Similarity scores are not calibrated probabilities.",
        ],
        "candidate_detection": _rates(actual, candidate_predictions),
        "automatic_grouping": _rates(actual, auto_predictions),
        "language_candidate_detection": {
            language: _rates(group["actual"], group["predicted"])
            for language, group in sorted(by_language.items())
        },
        "geographic_compatibility_accuracy": round(
            sum(
                bool(item["compatibility"]["geographic"])
                == bool(pair["label"])
                for item, pair in zip(evaluations, pairs)
            )
            / len(pairs),
            4,
        ),
        "temporal_compatibility_accuracy": round(
            sum(
                bool(item["compatibility"]["temporal"])
                == bool(pair["label"])
                for item, pair in zip(evaluations, pairs)
            )
            / len(pairs),
            4,
        ),
        "pair_results": evaluations,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
