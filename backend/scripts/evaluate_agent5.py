import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.predictive.historical import HistoricalAnalyzer, HistoricalCase


def _same_group(
    case: HistoricalCase,
    level: str,
    department: str | None,
    category: str | None,
) -> bool:
    normalize = lambda value: " ".join((value or "").casefold().split())
    if level == "DEPARTMENT_CATEGORY":
        return normalize(case.department) == normalize(department) and normalize(
            case.category
        ) == normalize(category)
    if level == "DEPARTMENT":
        return normalize(case.department) == normalize(department)
    if level == "CATEGORY":
        return normalize(case.category) == normalize(category)
    return True


def _training_cohort(
    analyzer: HistoricalAnalyzer,
    training: list[HistoricalCase],
    department: str,
    category: str,
) -> tuple[str | None, list[HistoricalCase]]:
    for level in ("DEPARTMENT_CATEGORY", "DEPARTMENT", "CATEGORY", "OVERALL"):
        cohort = [
            case
            for case in training
            if _same_group(
                case,
                level,
                department if level in {"DEPARTMENT_CATEGORY", "DEPARTMENT"} else None,
                category if level in {"DEPARTMENT_CATEGORY", "CATEGORY"} else None,
            )
        ]
        if (
            len(cohort) >= analyzer.min_cohort_sample
            and sum(case.resolved for case in cohort) >= analyzer.min_completed_sample
        ):
            return level, cohort
    return None, []


def _training_observations(
    records: list[HistoricalCase], cutoff
) -> list[HistoricalCase]:
    observations = []
    for case in records:
        if case.created_at >= cutoff:
            continue
        cutoff_hours = (cutoff - case.created_at).total_seconds() / 3600
        if cutoff_hours <= 0:
            continue
        resolution_time = (
            case.created_at + timedelta(hours=case.resolution_hours)
            if case.resolved and case.resolution_hours is not None
            else None
        )
        event_observed = resolution_time is not None and resolution_time <= cutoff
        observed_hours = (
            case.resolution_hours if event_observed else cutoff_hours
        )
        observations.append(
            HistoricalCase(
                grievance_id=case.grievance_id,
                category_id=case.category_id,
                category=case.category,
                department_id=case.department_id,
                department=case.department,
                locality=None,
                status="Resolved at evaluation cutoff"
                if event_observed
                else "Right-censored at evaluation cutoff",
                created_at=case.created_at,
                observed_hours=observed_hours,
                resolved=event_observed,
                resolution_hours=observed_hours if event_observed else None,
                sla_hours=case.sla_hours,
                data_origin=case.data_origin,
            )
        )
    return observations


def evaluate(threshold: float = 0.5) -> dict:
    if not 0 < threshold < 1:
        raise ValueError("The retrospective classification threshold must be between 0 and 1.")
    analyzer = HistoricalAnalyzer()
    eligible = sorted(
        (
            case
            for case in analyzer.records
            if case.resolved
            and case.sla_hours is not None
            and case.resolution_hours is not None
        ),
        key=lambda case: case.created_at,
    )
    if len(eligible) < 20:
        raise ValueError("At least 20 completed, SLA-mapped cases are required.")

    split_index = min(len(eligible) - 1, int(len(eligible) * 0.8))
    cutoff = eligible[split_index].created_at
    training = _training_observations(analyzer.records, cutoff)
    test_cases = [
        case
        for case in eligible
        if case.created_at >= cutoff and case.sla_hours is not None
    ]
    counts = {"true_positive": 0, "false_positive": 0, "true_negative": 0, "false_negative": 0}
    predicted = 0
    missing_cohort = 0
    for case in test_cases:
        level, cohort = _training_cohort(
            analyzer, training, case.department, case.category
        )
        if level is None:
            missing_cohort += 1
            continue
        estimate = analyzer.conditional_breach_estimate(
            cohort,
            elapsed_hours=0,
            deadline_hours=case.sla_hours,
        )
        if estimate is None:
            missing_cohort += 1
            continue
        predicted += 1
        actual_breach = case.resolution_hours > case.sla_hours
        predicted_breach = estimate >= threshold
        if actual_breach and predicted_breach:
            counts["true_positive"] += 1
        elif actual_breach:
            counts["false_negative"] += 1
        elif predicted_breach:
            counts["false_positive"] += 1
        else:
            counts["true_negative"] += 1

    tp = counts["true_positive"]
    fp = counts["false_positive"]
    tn = counts["true_negative"]
    fn = counts["false_negative"]
    actual_breaches = tp + fn
    actual_non_breaches = tn + fp
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    specificity = tn / (tn + fp) if tn + fp else None
    accuracy = (tp + tn) / predicted if predicted else None
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision is not None and recall is not None and precision + recall
        else None
    )
    return {
        "evaluation_type": "chronological holdout, individual grievance SLA-breach classification",
        "data_source": str(
            analyzer.history_path.relative_to(PROJECT_ROOT)
            if analyzer.history_path.is_relative_to(PROJECT_ROOT)
            else analyzer.history_path.name
        ),
        "data_origin": analyzer.quality["data_origin"],
        "synthetic_demo_only": analyzer.quality["synthetic_demo_only"],
        "cutoff": cutoff.isoformat(),
        "training_observations": len(training),
        "test_completed_cases": len(test_cases),
        "predictions_with_sufficient_cohort": predicted,
        "coverage_percent": round(100 * predicted / len(test_cases), 2)
        if test_cases
        else None,
        "insufficient_cohort_cases": missing_cohort,
        "classification_threshold": threshold,
        "actual_breach_rate_percent": round(
            100 * actual_breaches / predicted, 2
        )
        if predicted
        else None,
        "majority_class_baseline_accuracy": round(
            max(actual_breaches, actual_non_breaches) / predicted, 4
        )
        if predicted
        else None,
        "confusion_matrix": counts,
        "accuracy": round(accuracy, 4) if accuracy is not None else None,
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
        "specificity": round(specificity, 4) if specificity is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "limitations": [
            "All source records are synthetic demo data; metrics are not government or production performance.",
            "The time split uses only records created before the cutoff and censors training cases at that cutoff.",
            "The binary threshold is an evaluation setting, not a calibrated probability or policy rule.",
            "Metrics classify individual SLA outcomes, not category-level accuracy or incident recurrence.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate Agent 5 with a chronological synthetic-data holdout."
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.25,
        help="Retrospective classification threshold (default: Agent 5 medium-risk 0.25).",
    )
    args = parser.parse_args()
    print(json.dumps(evaluate(args.threshold), indent=2))


if __name__ == "__main__":
    main()
