from __future__ import annotations

import csv
import math
import os
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median


PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_HISTORY_PATH = PROJECT_ROOT / "datasets" / "V1" / "mock_grievance_history.csv"
DEFAULT_CATEGORY_PATH = PROJECT_ROOT / "datasets" / "V1" / "grievance_category_master.csv"
DEFAULT_DEPARTMENT_PATH = PROJECT_ROOT / "datasets" / "V1" / "department_directory.csv"
COMPLETED_STATUSES = {"resolved", "closed"}
ACTIVE_STATUSES = {"submitted", "in progress", "escalated", "pending", "under review"}
METHOD_VERSION = "agent5-kaplan-meier-baseline-v2"


@dataclass(frozen=True)
class HistoricalCase:
    grievance_id: str
    category_id: str
    category: str
    department_id: str
    department: str
    locality: str | None
    status: str
    created_at: datetime
    observed_hours: float
    resolved: bool
    resolution_hours: float | None
    sla_hours: float | None
    data_origin: str


def parse_timestamp(value: str | None) -> datetime | None:
    if not value or not value.strip():
        return None
    raw = value.strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def quantile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _rounded(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def _truth(value: str | None) -> bool:
    return (value or "").strip().casefold() in {"true", "1", "yes"}


class HistoricalAnalyzer:
    def __init__(
        self,
        history_path: Path = DEFAULT_HISTORY_PATH,
        category_path: Path = DEFAULT_CATEGORY_PATH,
        department_path: Path = DEFAULT_DEPARTMENT_PATH,
        min_cohort_sample: int | None = None,
        min_completed_sample: int | None = None,
    ):
        self.history_path = Path(history_path)
        self.category_path = Path(category_path)
        self.department_path = Path(department_path)
        self.min_cohort_sample = min_cohort_sample or int(
            os.getenv("AGENT5_MIN_COHORT_SAMPLE", "20")
        )
        self.min_completed_sample = min_completed_sample or int(
            os.getenv("AGENT5_MIN_COMPLETED_SAMPLE", "10")
        )
        if self.min_cohort_sample < 1 or self.min_completed_sample < 1:
            raise ValueError("Agent 5 historical cohort minimums must be positive.")
        self.excluded_counts: Counter[str] = Counter()
        self.privacy_excluded_by_department: Counter[tuple[str, str]] = Counter()
        self.quality: dict = {}
        self.records = self._load()

    @staticmethod
    def _read_csv(path: Path) -> list[dict[str, str]]:
        if not path.is_file():
            raise FileNotFoundError(f"Predictive data source is unavailable: {path.name}")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def _load(self) -> list[HistoricalCase]:
        categories = {
            row["category_id"]: row for row in self._read_csv(self.category_path)
        }
        departments = {
            row["department_id"]: row["department_name"]
            for row in self._read_csv(self.department_path)
        }
        source_rows = self._read_csv(self.history_path)
        self.quality["total_records"] = len(source_rows)

        parsed_rows = []
        seen_ids: set[str] = set()
        timestamps: list[datetime] = []
        valid_creation = 0
        for row in source_rows:
            case_id = (row.get("grievance_id") or "").strip()
            if not case_id:
                self.excluded_counts["missing_grievance_id"] += 1
                continue
            if case_id in seen_ids:
                self.excluded_counts["duplicate_grievance_id"] += 1
                continue
            seen_ids.add(case_id)
            created_at = parse_timestamp(row.get("submission_date"))
            if created_at is None:
                self.excluded_counts["missing_or_invalid_creation_timestamp"] += 1
                continue
            valid_creation += 1
            sensitive = _truth(row.get("sensitive"))
            identity_hiding = _truth(row.get("identity_hiding"))
            department_name = departments.get(
                (row.get("department_id") or "").strip()
            )
            if sensitive:
                self.excluded_counts["sensitive_record"] += 1
                if department_name:
                    self.privacy_excluded_by_department[
                        (department_name, "sensitive_record")
                    ] += 1
            if identity_hiding:
                self.excluded_counts["identity_hiding_record"] += 1
                if department_name:
                    self.privacy_excluded_by_department[
                        (department_name, "identity_hiding_record")
                    ] += 1
            if sensitive or identity_hiding:
                self.excluded_counts["privacy_restricted_record"] += 1
                if department_name:
                    self.privacy_excluded_by_department[
                        (department_name, "privacy_restricted_record")
                    ] += 1
                continue
            resolution_at = parse_timestamp(row.get("resolution_date"))
            timestamps.append(created_at)
            if resolution_at is not None:
                timestamps.append(resolution_at)
            parsed_rows.append((row, case_id, created_at, resolution_at))

        cutoff = max(timestamps, default=None)
        cases: list[HistoricalCase] = []
        valid_sla = 0
        mapped_category = 0
        mapped_department = 0
        eligible_resolved = 0
        eligible_within_sla = 0
        eligible_beyond_sla = 0

        for row, case_id, created_at, resolution_at in parsed_rows:
            status = (row.get("status") or "").strip()
            normalized_status = status.casefold()
            category_id = (row.get("category_id") or "").strip()
            department_id = (row.get("department_id") or "").strip()
            category_row = categories.get(category_id)
            department = departments.get(department_id)
            if category_row:
                mapped_category += 1
                configured_department_id = (
                    category_row.get("responsible_department_id") or ""
                ).strip()
                if configured_department_id and department_id != configured_department_id:
                    self.excluded_counts["department_category_mapping_mismatch"] += 1
            else:
                self.excluded_counts["unmapped_category_id"] += 1
            if department:
                mapped_department += 1
            else:
                self.excluded_counts["unmapped_department_id"] += 1
            if not category_row or not department:
                continue

            try:
                recorded_sla_days = float((row.get("sla_days") or "").strip())
            except (TypeError, ValueError):
                recorded_sla_days = 0
            if recorded_sla_days > 0:
                sla_hours = recorded_sla_days * 24
                valid_sla += 1
                try:
                    configured_sla_days = float(category_row["sla_days"])
                except (KeyError, TypeError, ValueError):
                    configured_sla_days = 0
                if configured_sla_days > 0 and not math.isclose(
                    recorded_sla_days, configured_sla_days
                ):
                    self.excluded_counts["recorded_sla_v1_policy_mismatch"] += 1
            else:
                try:
                    configured_sla_days = float(category_row["sla_days"])
                except (KeyError, TypeError, ValueError):
                    configured_sla_days = 0
                sla_hours = configured_sla_days * 24 if configured_sla_days > 0 else None
                if sla_hours is None:
                    self.excluded_counts["missing_or_invalid_sla_mapping"] += 1
                else:
                    self.excluded_counts["sla_fallback_to_v1_category_master"] += 1

            resolution_hours = None
            if normalized_status in COMPLETED_STATUSES:
                if resolution_at is None:
                    self.excluded_counts["completed_without_valid_resolution_timestamp"] += 1
                    continue
                resolution_hours = (
                    resolution_at - created_at
                ).total_seconds() / 3600
                if resolution_hours < 0:
                    self.excluded_counts["resolution_before_creation"] += 1
                    continue
                observed_hours = resolution_hours
                resolved = True
                if sla_hours is not None:
                    eligible_resolved += 1
                    if resolution_hours <= sla_hours:
                        eligible_within_sla += 1
                    else:
                        eligible_beyond_sla += 1
            elif normalized_status in ACTIVE_STATUSES:
                self.excluded_counts["not_completed_for_resolution_compliance"] += 1
                if resolution_at is not None:
                    self.excluded_counts["active_status_with_resolution_timestamp"] += 1
                    continue
                if cutoff is None or cutoff <= created_at:
                    self.excluded_counts["active_case_without_observation_window"] += 1
                    continue
                observed_hours = (cutoff - created_at).total_seconds() / 3600
                resolved = False
            else:
                self.excluded_counts["unknown_status"] += 1
                continue

            locality = (
                (row.get("broad_location_locality") or "").strip()
                or (row.get("broad_location_taluka") or "").strip()
                or None
            )
            cases.append(
                HistoricalCase(
                    grievance_id=case_id,
                    category_id=category_id,
                    category=(row.get("category") or category_row["category"]).strip(),
                    department_id=department_id,
                    department=department,
                    locality=locality,
                    status=status,
                    created_at=created_at,
                    observed_hours=observed_hours,
                    resolved=resolved,
                    resolution_hours=resolution_hours,
                    sla_hours=sla_hours,
                    data_origin=(row.get("data_origin") or "UNKNOWN").strip(),
                )
            )

        self.quality.update(
            {
                "unique_records": len(seen_ids),
                "eligible_records": len(cases),
                "valid_creation_timestamps": valid_creation,
                "mapped_category_records": mapped_category,
                "mapped_department_records": mapped_department,
                "valid_recorded_sla_mappings": valid_sla,
                "eligible_completed_cases": eligible_resolved,
                "resolved_within_sla": eligible_within_sla,
                "resolved_beyond_sla": eligible_beyond_sla,
                "resolution_duration_denominator": eligible_resolved,
                "sla_compliance_percent": (
                    round(100 * eligible_within_sla / eligible_resolved, 2)
                    if eligible_resolved
                    else None
                ),
                "data_cutoff": cutoff.isoformat() if cutoff else None,
                "policy_comparison": (
                    "The dataset contains per-record sla_days, which are checked against "
                    "the V1 category master at load time. It has no per-record policy "
                    "version, so V1 is a source proxy rather than proof of the exact "
                    "policy active when each case was submitted."
                ),
                "recorded_sla_v1_mismatches": self.excluded_counts[
                    "recorded_sla_v1_policy_mismatch"
                ],
                "department_category_mapping_mismatches": self.excluded_counts[
                    "department_category_mapping_mismatch"
                ],
                "data_origin": sorted({case.data_origin for case in cases}),
                "synthetic_demo_only": bool(cases)
                and all(case.data_origin == "SYNTHETIC_DEMO" for case in cases),
                "excluded_counts": dict(sorted(self.excluded_counts.items())),
            }
        )
        return cases

    def _group_metrics(self, cases: list[HistoricalCase]) -> dict:
        resolved = [
            case
            for case in cases
            if case.resolved
            and case.resolution_hours is not None
            and case.sla_hours is not None
        ]
        durations = [case.resolution_hours for case in resolved if case.resolution_hours is not None]
        within = sum(
            case.resolution_hours <= case.sla_hours
            for case in resolved
            if case.resolution_hours is not None and case.sla_hours is not None
        )
        count = len(resolved)
        return {
            "eligible_resolved": count,
            "resolved_within_sla": within,
            "resolved_beyond_sla": count - within,
            "sla_compliance_percent": round(100 * within / count, 2) if count else None,
            "average_resolution_hours": _rounded(mean(durations)) if durations else None,
            "median_resolution_hours": _rounded(median(durations)) if durations else None,
            "p75_resolution_hours": (
                _rounded(quantile(durations, 0.75)) if len(durations) >= 4 else None
            ),
            "p90_resolution_hours": (
                _rounded(quantile(durations, 0.90)) if len(durations) >= 10 else None
            ),
            "sample_sufficient": count >= self.min_completed_sample,
            "denominator": "completed cases with valid creation, resolution and SLA",
        }

    def report(self) -> dict:
        by_department: dict[str, list[HistoricalCase]] = defaultdict(list)
        by_category: dict[tuple[str, str], list[HistoricalCase]] = defaultdict(list)
        by_pair: dict[tuple[str, str, str], list[HistoricalCase]] = defaultdict(list)
        for case in self.records:
            by_department[case.department].append(case)
            by_category[(case.category_id, case.category)].append(case)
            by_pair[(case.department_id, case.department, case.category_id)].append(case)

        department_metrics = [
            {
                "department_id": key,
                "department": name,
                **self._group_metrics(cases),
            }
            for (key, name), cases in sorted(
                {
                    (case.department_id, case.department): by_department[case.department]
                    for case in self.records
                }.items()
            )
        ]
        category_metrics = [
            {
                "category_id": category_id,
                "category": category,
                **self._group_metrics(cases),
            }
            for (category_id, category), cases in sorted(by_category.items())
        ]
        pair_metrics = [
            {
                "department_id": department_id,
                "department": department,
                "category_id": category_id,
                "report_count": len(cases),
                **self._group_metrics(cases),
            }
            for (department_id, department, category_id), cases in sorted(by_pair.items())
        ]
        durations = [
            case.resolution_hours
            for case in self.records
            if case.resolved
            and case.resolution_hours is not None
            and case.sla_hours is not None
        ]
        monthly: dict[str, list[HistoricalCase]] = defaultdict(list)
        for case in self.records:
            if case.resolved and case.sla_hours is not None:
                monthly[case.created_at.strftime("%Y-%m")].append(case)

        return {
            "source": str(self.history_path.relative_to(PROJECT_ROOT))
            if self.history_path.is_relative_to(PROJECT_ROOT)
            else self.history_path.name,
            "method_version": METHOD_VERSION,
            "quality": self.quality,
            "overall": {
                **self._group_metrics(self.records),
                "average_resolution_hours": _rounded(mean(durations)) if durations else None,
                "median_resolution_hours": _rounded(median(durations)) if durations else None,
            },
            "departments": department_metrics,
            "categories": category_metrics,
            "department_category": pair_metrics,
            "monthly_trends": [
                {
                    "month": month,
                    **self._group_metrics(cases),
                }
                for month, cases in sorted(monthly.items())
            ],
            "repeated_delay_groups": [
                row
                for row in pair_metrics
                if row["eligible_resolved"] >= self.min_completed_sample
                and row["resolved_beyond_sla"] >= 3
            ],
            "limitations": [
                "All source records are labelled SYNTHETIC_DEMO, not government performance data.",
                "Sensitive and identity-hiding records are excluded from historical cohorts and recurrence analysis.",
                "The dataset has no per-row policy version; recorded SLA days were checked against V1 category configuration.",
                "Completed-case compliance excludes unresolved and incomplete records from its denominator.",
                "Historical department/category proportions are descriptive and not calibrated for live individual cases.",
            ],
        }

    def _cases_for_cohort(
        self, department_id: str | None, category_id: str | None
    ) -> list[HistoricalCase]:
        return [
            case
            for case in self.records
            if (department_id is None or case.department_id == department_id)
            and (category_id is None or case.category_id == category_id)
        ]

    def select_cohort(
        self, department_id: str | None, category_id: str | None
    ) -> tuple[str | None, list[HistoricalCase]]:
        candidates = [
            ("DEPARTMENT_CATEGORY", department_id, category_id),
            ("DEPARTMENT", department_id, None),
            ("CATEGORY", None, category_id),
            ("OVERALL", None, None),
        ]
        for level, department, category in candidates:
            if level in {"DEPARTMENT_CATEGORY", "DEPARTMENT"} and not department:
                continue
            if level == "CATEGORY" and not category:
                continue
            cases = self._cases_for_cohort(department, category)
            completed = sum(case.resolved for case in cases)
            if (
                len(cases) >= self.min_cohort_sample
                and completed >= self.min_completed_sample
            ):
                return level, cases
        return None, []

    def select_cohort_by_names(
        self, department: str | None, category: str | None
    ) -> tuple[str | None, list[HistoricalCase]]:
        normalize = lambda value: " ".join((value or "").casefold().split())
        wanted_department = normalize(department)
        wanted_category = normalize(category)
        candidates = [
            (
                "DEPARTMENT_CATEGORY",
                lambda case: bool(wanted_department)
                and bool(wanted_category)
                and normalize(case.department) == wanted_department
                and normalize(case.category) == wanted_category,
            ),
            (
                "DEPARTMENT",
                lambda case: bool(wanted_department)
                and normalize(case.department) == wanted_department,
            ),
            (
                "CATEGORY",
                lambda case: bool(wanted_category)
                and normalize(case.category) == wanted_category,
            ),
        ]
        for level, predicate in candidates:
            cases = [case for case in self.records if predicate(case)]
            if (
                len(cases) >= self.min_cohort_sample
                and sum(case.resolved for case in cases) >= self.min_completed_sample
            ):
                return level, cases
        cases = self.records
        if (
            len(cases) >= self.min_cohort_sample
            and sum(case.resolved for case in cases) >= self.min_completed_sample
        ):
            return "OVERALL", cases
        return None, []

    @staticmethod
    def _survival(cases: list[HistoricalCase], elapsed_hours: float) -> float | None:
        if not cases:
            return None
        event_times = sorted(
            {
                case.observed_hours
                for case in cases
                if case.resolved and case.observed_hours <= elapsed_hours
            }
        )
        survival = 1.0
        for event_time in event_times:
            at_risk = sum(case.observed_hours >= event_time for case in cases)
            events = sum(
                case.resolved and case.observed_hours == event_time for case in cases
            )
            if at_risk <= 0:
                continue
            survival *= 1 - events / at_risk
        return max(0.0, min(1.0, survival))

    def conditional_breach_estimate(
        self,
        cases: list[HistoricalCase],
        elapsed_hours: float,
        deadline_hours: float,
    ) -> float | None:
        if (
            len(cases) < self.min_cohort_sample
            or sum(case.resolved for case in cases) < self.min_completed_sample
            or deadline_hours <= elapsed_hours
        ):
            return None
        survival_at_age = self._survival(cases, elapsed_hours)
        survival_at_deadline = self._survival(cases, deadline_hours)
        if survival_at_age is None or survival_at_age <= 0 or survival_at_deadline is None:
            return None
        return max(
            0.0,
            min(1.0, 1 - survival_at_deadline / survival_at_age),
        )

    def recurrence_patterns(self, window_days: int = 90) -> list[dict]:
        if window_days < 7 or window_days > 365:
            raise ValueError("Recurrence window must be between 7 and 365 days.")
        if not self.records:
            return []
        latest = max(case.created_at for case in self.records)
        current_start = latest - timedelta(days=window_days)
        prior_start = current_start - timedelta(days=window_days)
        grouped: dict[tuple[str, str, str], list[HistoricalCase]] = defaultdict(list)
        for case in self.records:
            if case.locality:
                grouped[(case.category, case.department, case.locality)].append(case)

        min_reports = max(3, int(os.getenv("AGENT5_MIN_RECURRENCE_REPORTS", "3")))
        patterns = []
        for (category, department, locality), cases in grouped.items():
            current_count = sum(case.created_at >= current_start for case in cases)
            prior_count = sum(
                prior_start <= case.created_at < current_start for case in cases
            )
            if current_count + prior_count < min_reports:
                continue
            patterns.append(
                {
                    "source": "SYNTHETIC_HISTORICAL_REPORTS",
                    "category": category,
                    "department": department,
                    "location_level": "broad_locality",
                    "location": locality,
                    "observation_start": prior_start.isoformat(),
                    "observation_end": latest.isoformat(),
                    "window_days": window_days,
                    "current_period_reports": current_count,
                    "previous_period_reports": prior_count,
                    "distinct_grievances": len({case.grievance_id for case in cases}),
                    "distinct_incidents": None,
                    "incident_deduplication_available": False,
                    "trend": (
                        "INCREASING"
                        if current_count > prior_count
                        else "STABLE_OR_DECREASING"
                    ),
                    "confidence": "LOW_SYNTHETIC_REPORT_PATTERN",
                    "evidence": (
                        "Counts distinct synthetic grievance references; the historical "
                        "dataset has no incident identifier, so same-incident reports "
                        "cannot be deduplicated."
                    ),
                    "recommended_attention": (
                        "Review the locality/category pattern and validate root incidents "
                        "before preventive action."
                    ),
                }
            )
        return sorted(
            patterns,
            key=lambda item: (
                item["current_period_reports"] + item["previous_period_reports"],
                item["current_period_reports"] - item["previous_period_reports"],
            ),
            reverse=True,
        )[:50]
