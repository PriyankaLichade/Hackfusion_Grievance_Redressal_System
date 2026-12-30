from __future__ import annotations

import hashlib
import logging
import math
import os
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.intake.agent import ConversationalIntakeAgent
from app.agents.predictive.historical import HistoricalAnalyzer, METHOD_VERSION
from app.models.auth import Officer
from app.models.grievance import Grievance
from app.models.incident import Incident, IncidentGrievance
from app.models.prediction import (
    Agent5AlertEvent,
    Agent5EscalationAlert,
    Agent5MonitorLock,
    Agent5Prediction,
)

LOGGER = logging.getLogger(__name__)
COMPLETED_STATUSES = {"resolved", "closed"}
RISK_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
MONITOR_LOCK_ID = "agent5-proactive-monitor"


class PredictionUnavailableError(RuntimeError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _round(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


@lru_cache(maxsize=1)
def get_historical_analyzer() -> HistoricalAnalyzer:
    return HistoricalAnalyzer()


class Agent5Service:
    def __init__(
        self,
        db: Session,
        historical: HistoricalAnalyzer | None = None,
    ):
        self.db = db
        self.historical = historical or get_historical_analyzer()

    @staticmethod
    def _thresholds() -> dict[str, float]:
        try:
            thresholds = {
                "medium": float(os.getenv("AGENT5_MEDIUM_RISK_THRESHOLD", "0.25")),
                "high": float(os.getenv("AGENT5_HIGH_RISK_THRESHOLD", "0.50")),
                "critical": float(os.getenv("AGENT5_CRITICAL_RISK_THRESHOLD", "0.70")),
            }
            imminent_hours = float(os.getenv("AGENT5_IMMINENT_HOURS", "24"))
            critical_hours = float(os.getenv("AGENT5_CRITICAL_HOURS", "6"))
            early_warning_hours = float(
                os.getenv("AGENT5_EARLY_WARNING_HOURS", "72")
            )
            workload_multiplier = float(
                os.getenv("AGENT5_WORKLOAD_PRESSURE_MULTIPLIER", "1.25")
            )
        except ValueError as exc:
            raise ValueError("Agent 5 thresholds and lead times must be numeric.") from exc
        numeric_values = [
            *thresholds.values(),
            imminent_hours,
            critical_hours,
            early_warning_hours,
            workload_multiplier,
        ]
        if not (
            all(math.isfinite(value) for value in numeric_values)
            and (
                0
                < thresholds["medium"]
                < thresholds["high"]
                < thresholds["critical"]
                <= 1
            )
            and 0 < critical_hours <= imminent_hours <= early_warning_hours
            and workload_multiplier >= 1
        ):
            raise ValueError(
                "Agent 5 thresholds must be ordered and lead times must be positive."
            )
        return {
            **thresholds,
            "imminent_hours": imminent_hours,
            "critical_hours": critical_hours,
            "early_warning_hours": early_warning_hours,
            "workload_multiplier": workload_multiplier,
        }

    def historical_report(self, department: str | None = None) -> dict:
        report = self.historical.report()
        if department is None:
            return report
        cases = [
            case for case in self.historical.records if case.department == department
        ]
        department_summary = self.historical._group_metrics(cases)
        origins = sorted({case.data_origin for case in cases})
        excluded_counts = {
            "not_completed_for_resolution_compliance": sum(
                not case.resolved for case in cases
            ),
            "completed_without_valid_sla": sum(
                case.resolved and case.sla_hours is None for case in cases
            ),
            "privacy_restricted_record": self.historical.privacy_excluded_by_department[
                (department, "privacy_restricted_record")
            ],
            "sensitive_record": self.historical.privacy_excluded_by_department[
                (department, "sensitive_record")
            ],
            "identity_hiding_record": self.historical.privacy_excluded_by_department[
                (department, "identity_hiding_record")
            ],
        }
        dept_cutoff = max(
            (
                case.created_at + timedelta(hours=case.observed_hours)
                for case in cases
            ),
            default=None,
        )
        report["overall"] = department_summary
        report["quality"] = {
            "total_records": len(cases),
            "unique_records": len({case.grievance_id for case in cases}),
            "eligible_records": len(cases),
            "valid_creation_timestamps": len(cases),
            "mapped_category_records": len(cases),
            "mapped_department_records": len(cases),
            "valid_recorded_sla_mappings": sum(
                case.sla_hours is not None for case in cases
            ),
            "eligible_completed_cases": department_summary["eligible_resolved"],
            "resolved_within_sla": department_summary["resolved_within_sla"],
            "resolved_beyond_sla": department_summary["resolved_beyond_sla"],
            "data_cutoff": dept_cutoff.isoformat() if dept_cutoff else None,
            "data_origin": origins,
            "synthetic_demo_only": bool(origins)
            and all(
                origin == "SYNTHETIC_DEMO" for origin in origins
            ),
            "policy_comparison": self.historical.quality.get("policy_comparison"),
            "excluded_counts": excluded_counts,
        }
        report["departments"] = [
            item for item in report["departments"] if item["department"] == department
        ]
        report["department_category"] = [
            item
            for item in report["department_category"]
            if item["department"] == department
        ]
        category_ids = {
            item["category_id"] for item in report["department_category"]
        }
        report["categories"] = [
            item for item in report["categories"] if item["category_id"] in category_ids
        ]
        report["monthly_trends"] = self._department_monthly_trends(department)
        report["repeated_delay_groups"] = [
            item
            for item in report["repeated_delay_groups"]
            if item["department"] == department
        ]
        return report

    def _department_monthly_trends(self, department: str) -> list[dict]:
        cases = [
            case
            for case in self.historical.records
            if case.department == department and case.resolved and case.sla_hours is not None
        ]
        groups: dict[str, list] = defaultdict(list)
        for case in cases:
            groups[case.created_at.strftime("%Y-%m")].append(case)
        return [
            {
                "month": month,
                "eligible_resolved": len(rows),
                "resolved_within_sla": sum(
                    row.resolution_hours is not None
                    and row.sla_hours is not None
                    and row.resolution_hours <= row.sla_hours
                    for row in rows
                ),
                "sla_compliance_percent": _round(
                    100
                    * sum(
                        row.resolution_hours is not None
                        and row.sla_hours is not None
                        and row.resolution_hours <= row.sla_hours
                        for row in rows
                    )
                    / len(rows)
                )
                if rows
                else None,
            }
            for month, rows in sorted(groups.items())
        ]

    def _department_load(self) -> tuple[dict[str, int], float]:
        rows = (
            self.db.query(Grievance.department, func.count(Grievance.id))
            .filter(func.lower(Grievance.status).notin_(COMPLETED_STATUSES))
            .group_by(Grievance.department)
            .all()
        )
        loads = {department or "UNASSIGNED": count for department, count in rows}
        values = list(loads.values())
        p75 = self.historical_quantile(values, 0.75) if len(values) >= 4 else None
        return loads, p75 or 0.0

    @staticmethod
    def historical_quantile(values: list[int], percentile: float) -> float | None:
        from app.agents.predictive.historical import quantile

        return quantile([float(value) for value in values], percentile)

    @staticmethod
    def _configured_sla(grievance: Grievance) -> tuple[float | None, str | None, str | None]:
        if not grievance.category_id:
            return None, None, None
        agent = ConversationalIntakeAgent(grievance.policy_version or "V4")
        category = agent.get_category(grievance.category_id)
        try:
            sla_days = float(category["sla_days"])
        except (KeyError, TypeError, ValueError):
            return None, category.get("default_priority"), None
        if not math.isfinite(sla_days) or sla_days <= 0:
            return None, category.get("default_priority"), None
        return sla_days * 24, category.get("default_priority"), category.get("escalation_hours")

    def _incident_evidence(self, grievance_id: str) -> dict:
        association = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.grievance_id == grievance_id,
                IncidentGrievance.active.is_(True),
            )
            .first()
        )
        if association is None:
            return {"available": False}
        incident = self.db.get(Incident, association.incident_id)
        if incident is None:
            return {"available": False}
        report_count = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.incident_id == incident.id,
                IncidentGrievance.active.is_(True),
            )
            .count()
        )
        return {
            "available": True,
            "incident_id": incident.incident_id,
            "incident_status": incident.incident_status,
            "active_report_count": report_count,
            "distinct_incident": True,
        }

    @staticmethod
    def _minimum_risk(current: str, floor: str) -> str:
        return floor if RISK_ORDER.get(floor, -1) > RISK_ORDER.get(current, -1) else current

    def _get_risk_level(
        self,
        *,
        estimate: float | None,
        remaining_hours: float,
        priority: str | None,
        workload_pressure: bool,
        thresholds: dict[str, float],
    ) -> tuple[str, bool]:
        if estimate is None:
            risk = "UNKNOWN"
        elif estimate >= thresholds["critical"]:
            risk = "CRITICAL"
        elif estimate >= thresholds["high"]:
            risk = "HIGH"
        elif estimate >= thresholds["medium"]:
            risk = "MEDIUM"
        else:
            risk = "LOW"

        if remaining_hours <= thresholds["critical_hours"]:
            risk = "CRITICAL"
        elif remaining_hours <= thresholds["imminent_hours"]:
            risk = self._minimum_risk(risk, "HIGH") if risk != "UNKNOWN" else "HIGH"
        elif remaining_hours <= thresholds["early_warning_hours"] and risk not in {
            "UNKNOWN",
            "LOW",
        }:
            risk = self._minimum_risk(risk, "MEDIUM")

        normalized_priority = (priority or "").strip().upper()
        if normalized_priority == "CRITICAL" and risk not in {"UNKNOWN", "CRITICAL"}:
            risk = self._minimum_risk(risk, "HIGH")
        elif normalized_priority == "HIGH" and risk in {"LOW", "MEDIUM"}:
            risk = "MEDIUM"
        if workload_pressure and risk == "MEDIUM":
            risk = "HIGH"
        return risk, remaining_hours <= thresholds["imminent_hours"]

    @staticmethod
    def _breach_classification(
        remaining_hours: float,
        estimate: float | None,
        threshold: float,
        imminent_hours: float,
    ) -> str:
        if remaining_hours <= 0:
            return "ACTUAL_BREACH"
        if remaining_hours <= imminent_hours:
            return "IMMINENT_BREACH"
        if estimate is not None and estimate >= threshold:
            return "PREDICTED_BREACH"
        return "NO_BREACH_PREDICTED"

    def _department_workload(self, department: str | None) -> tuple[int, float, bool]:
        loads, p75 = self._department_load()
        count = loads.get(department or "UNASSIGNED", 0)
        multiplier = self._thresholds()["workload_multiplier"]
        pressure = p75 > 0 and count > p75 * multiplier
        return count, p75, pressure

    def _resolve_recipients(self, department: str | None, stage: str) -> tuple[str, list[str]]:
        if stage in {"DEPARTMENT_EARLY_WARNING"}:
            role_label = "department_officer"
            roles = {"officer"}
        else:
            role_label = "department_supervisor"
            roles = {"supervisor", "department_supervisor", "admin"}
        query = self.db.query(Officer.id)
        if department:
            query = query.filter(func.lower(Officer.department) == department.casefold())
        query = query.filter(func.lower(Officer.role).in_(roles))
        return role_label, [row[0] for row in query.all()]

    def _alert_stage(
        self, prediction: dict, thresholds: dict[str, float]
    ) -> tuple[str, str] | None:
        classification = prediction["breach_classification"]
        risk = prediction["risk_level"]
        remaining = prediction["remaining_hours"]
        if classification == "ACTUAL_BREACH":
            return "ACTUAL_BREACH", "ACTUAL_BREACH"
        if risk == "CRITICAL":
            return "PRE_BREACH", "CRITICAL_PRE_BREACH"
        if risk == "HIGH":
            if remaining <= thresholds["early_warning_hours"]:
                return "PRE_BREACH", "SUPERVISOR_HIGH_RISK"
            return "PRE_BREACH", "DEPARTMENT_EARLY_WARNING"
        if (
            risk == "MEDIUM"
            and remaining <= thresholds["early_warning_hours"]
        ):
            return "PRE_BREACH", "DEPARTMENT_EARLY_WARNING"
        return None

    def _record_alert(self, prediction_row: Agent5Prediction, result: dict) -> str | None:
        thresholds = self._thresholds()
        stage_result = self._alert_stage(result, thresholds)
        if stage_result is None or not result.get("sla_deadline"):
            return None
        alert_type, stage = stage_result
        deadline = as_utc(result["sla_deadline"])
        stable = "|".join(
            (
                result["grievance_id"],
                deadline.isoformat() if deadline else "missing",
                stage,
                alert_type,
            )
        )
        idempotency_key = hashlib.sha256(stable.encode("utf-8")).hexdigest()
        existing = (
            self.db.query(Agent5EscalationAlert)
            .filter(Agent5EscalationAlert.idempotency_key == idempotency_key)
            .first()
        )
        role_label, recipient_ids = self._resolve_recipients(
            result["department"], stage
        )
        delivery_status = "PENDING" if recipient_ids else "NOT_CONFIGURED"
        delivery_note = (
            "Actionable alert is available in the authorized dashboard. No external email/SMS provider is configured."
            if recipient_ids
            else "No matching officer role is configured for this department/stage. Alert remains visible in the authorized dashboard; no external delivery is configured."
        )
        if existing:
            existing.prediction_id = prediction_row.id
            existing.risk_level = result["risk_level"]
            existing.remaining_hours = result["remaining_hours"]
            existing.reason = result["explanation"]
            existing.evidence_json = result["evidence"]
            existing.recipient_ids_json = recipient_ids
            if existing.delivery_status not in {"SENT", "DELIVERED"}:
                existing.delivery_status = delivery_status
                existing.delivery_note = delivery_note
            return existing.id

        alert = Agent5EscalationAlert(
            grievance_id=result["grievance_id"],
            prediction_id=prediction_row.id,
            idempotency_key=idempotency_key,
            department=result["department"],
            category=result["category"],
            risk_level=result["risk_level"],
            alert_type=alert_type,
            escalation_stage=stage,
            sla_deadline=deadline,
            remaining_hours=result["remaining_hours"],
            reason=result["explanation"],
            recommendation=result["recommended_intervention"],
            evidence_json=result["evidence"],
            recipient_role=role_label,
            recipient_ids_json=recipient_ids,
            delivery_status=delivery_status,
            delivery_note=delivery_note,
            retry_count=0,
        )
        try:
            with self.db.begin_nested():
                self.db.add(alert)
                self.db.flush()
                self.db.add(
                    Agent5AlertEvent(
                        alert_id=alert.id,
                        event_type="ALERT_CREATED",
                        delivery_status=delivery_status,
                        note=delivery_note,
                    )
                )
            return alert.id
        except IntegrityError:
            existing = (
                self.db.query(Agent5EscalationAlert)
                .filter(Agent5EscalationAlert.idempotency_key == idempotency_key)
                .first()
            )
            if existing is None:
                raise
            return existing.id

    @staticmethod
    def _serialize_prediction(row: Agent5Prediction) -> dict:
        return {
            "id": row.id,
            "grievance_id": row.grievance_id,
            "department": row.department,
            "category": row.category,
            "category_id": row.category_id,
            "submission_at": row.submission_at.isoformat() if row.submission_at else None,
            "sla_deadline": row.sla_deadline.isoformat() if row.sla_deadline else None,
            "elapsed_hours": row.elapsed_hours,
            "remaining_hours": row.remaining_hours,
            "predicted_resolution_hours": row.predicted_resolution_hours,
            "conditional_breach_estimate": row.conditional_breach_estimate,
            "risk_score": row.risk_score,
            "risk_score_type": row.risk_score_type,
            "risk_level": row.risk_level,
            "breach_classification": row.breach_classification,
            "cohort_level": row.cohort_level,
            "historical_sample_size": row.historical_sample_size,
            "historical_completed_count": row.historical_completed_count,
            "historical_censored_count": row.historical_censored_count,
            "data_reliability": row.data_reliability,
            "prediction_method_version": row.prediction_method_version,
            "prediction_method": row.prediction_method,
            "explanation": row.explanation,
            "recommended_intervention": row.recommended_intervention,
            "factors": row.factors_json or {},
            "evidence": row.evidence_json or {},
            "predicted_at": row.predicted_at.isoformat(),
        }

    @staticmethod
    def _serialize_alert(row: Agent5EscalationAlert) -> dict:
        return {
            "alert_id": row.id,
            "grievance_id": row.grievance_id,
            "department": row.department,
            "category": row.category,
            "risk_level": row.risk_level,
            "alert_type": row.alert_type,
            "escalation_stage": row.escalation_stage,
            "alert_reason": row.reason,
            "sla_deadline": row.sla_deadline.isoformat(),
            "remaining_hours": row.remaining_hours,
            "recommendation": row.recommendation,
            "supporting_evidence": row.evidence_json or {},
            "recipient_role": row.recipient_role,
            "delivery_status": row.delivery_status,
            "delivery_note": row.delivery_note,
            "retry_count": row.retry_count,
            "retry_status": (
                "NOT_CONFIGURED"
                if row.delivery_status == "NOT_CONFIGURED"
                else "NOT_SCHEDULED"
                if row.delivery_status == "PENDING"
                else row.delivery_status
            ),
            "acknowledged": row.acknowledged_at is not None,
            "acknowledged_at": row.acknowledged_at.isoformat()
            if row.acknowledged_at
            else None,
            "acknowledged_by": row.acknowledged_by,
            "prediction_id": row.prediction_id,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }

    def predict_grievance(
        self, grievance_id: str, now: datetime | None = None
    ) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        grievance = (
            self.db.query(Grievance)
            .filter(Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is None:
            raise LookupError("Grievance not found.")
        if (grievance.status or "").strip().casefold() in COMPLETED_STATUSES:
            return {
                "status": "NOT_ACTIVE",
                "grievance_id": grievance_id,
                "message": "Completed grievances are not included in active SLA risk predictions.",
            }

        now = as_utc(now or utc_now())
        created_at = as_utc(grievance.created_at)
        due_date = as_utc(grievance.due_date)
        configured_sla_hours = None
        priority = None
        policy_escalation_hours = None
        try:
            configured_sla_hours, priority, policy_escalation_hours = self._configured_sla(
                grievance
            )
        except (FileNotFoundError, ValueError, KeyError) as exc:
            LOGGER.warning(
                "Agent 5 policy lookup failed for grievance (%s).", type(exc).__name__
            )
        if due_date is None and created_at is not None and configured_sla_hours:
            due_date = created_at + timedelta(hours=configured_sla_hours)

        elapsed_hours = (
            max(0.0, (now - created_at).total_seconds() / 3600)
            if created_at is not None
            else None
        )
        remaining_hours = (
            (due_date - now).total_seconds() / 3600 if due_date is not None else None
        )
        data_reliability = "LOW_SYNTHETIC_HISTORICAL_BASELINE"
        cohort_level = None
        cohort: list = []
        estimate = None
        predicted_resolution = None
        risk_score = None
        risk_level = "UNKNOWN"
        imminent = False
        workload_pressure = False
        reasons = []
        evidence: dict[str, Any] = {
            "historical_source": str(self.historical.history_path.name),
            "historical_data_origin": self.historical.quality.get("data_origin", []),
            "policy_comparison": "Historical cohort SLAs use the dataset's recorded V1 SLA; current live deadline uses grievance due_date.",
        }

        if created_at is None:
            reasons.append("A valid grievance creation timestamp is unavailable.")
        elif due_date is None:
            reasons.append(
                "No authoritative SLA deadline or unambiguous category SLA configuration is available."
            )
        elif due_date < created_at:
            reasons.append("The recorded SLA deadline precedes grievance creation.")
        elif remaining_hours is not None and elapsed_hours is not None:
            cohort_level, cohort = self.historical.select_cohort_by_names(
                grievance.department, grievance.category
            )
            completed = [
                case.resolution_hours
                for case in cohort
                if case.resolved and case.resolution_hours is not None
            ]
            predicted_resolution = self.historical_quantile(completed, 0.5)
            deadline_hours = (due_date - created_at).total_seconds() / 3600
            if remaining_hours > 0 and elapsed_hours < deadline_hours:
                estimate = self.historical.conditional_breach_estimate(
                    cohort, elapsed_hours, deadline_hours
                )
            thresholds = self._thresholds()
            loads, workload_p75 = self._department_load()
            department_load = loads.get(grievance.department or "UNASSIGNED", 0)
            workload_pressure = (
                workload_p75 > 0
                and department_load
                > workload_p75 * thresholds["workload_multiplier"]
            )
            risk_level, imminent = self._get_risk_level(
                estimate=estimate,
                remaining_hours=remaining_hours,
                priority=priority,
                workload_pressure=workload_pressure,
                thresholds=thresholds,
            )
            if remaining_hours <= 0:
                breach_classification = "ACTUAL_BREACH"
                risk_level = "CRITICAL"
                risk_score = 100.0
                reasons.append(
                    f"The grievance is overdue by {abs(remaining_hours):.1f} hours."
                )
            else:
                breach_classification = self._breach_classification(
                    remaining_hours,
                    estimate,
                    thresholds["medium"],
                    thresholds["imminent_hours"],
                )
                if estimate is not None:
                    risk_score = estimate * 100
                    reasons.append(
                        f"Conditional Kaplan-Meier estimate from {cohort_level or 'no'} "
                        f"historical cohort ({len(cohort)} observations) is "
                        f"{estimate * 100:.1f}% through the recorded SLA deadline."
                    )
                else:
                    reasons.append(
                        "The historical cohort is insufficient for a conditional "
                        "survival estimate; no calibrated breach probability is produced."
                    )
                if imminent:
                    reasons.append(
                        f"Only {remaining_hours:.1f} hours remain before the SLA deadline."
                    )
            if predicted_resolution is not None:
                reasons.append(
                    f"Comparable completed grievances had a median resolution time "
                    f"of {predicted_resolution:.1f} hours (n={len(completed)})."
                )
            if priority:
                reasons.append(f"Configured policy priority is {priority}.")
            if workload_pressure:
                reasons.append(
                    f"Department open workload ({department_load}) is above the "
                    "configured relative pressure level."
                )
            if policy_escalation_hours:
                try:
                    evidence["policy_escalation_hours"] = float(policy_escalation_hours)
                except (TypeError, ValueError):
                    pass
            incident = self._incident_evidence(grievance_id)
            evidence["incident_context"] = incident
            if incident.get("available") and incident["active_report_count"] > 1:
                reasons.append(
                    f"Agent 4 links {incident['active_report_count']} active reports "
                    "to one incident; this is counted as one incident, not separate recurrences."
                )
            evidence.update(
                {
                    "cohort_level": cohort_level,
                    "cohort_observations": len(cohort),
                    "cohort_completed": len(completed),
                    "cohort_censored": max(0, len(cohort) - len(completed)),
                    "predicted_resolution_median_hours": _round(predicted_resolution),
                    "department_open_workload": department_load,
                    "department_load_p75": _round(workload_p75),
                    "conditional_breach_estimate": _round(estimate, 4),
                    "score_is_calibrated_probability": False,
                    "sample_sufficient": estimate is not None,
                    "synthetic_demo_history": True,
                }
            )
        else:
            breach_classification = "UNAVAILABLE"

        if due_date is None or created_at is None or (
            due_date is not None and created_at is not None and due_date < created_at
        ):
            breach_classification = "UNAVAILABLE"
            evidence.update(
                {
                    "cohort_level": None,
                    "cohort_observations": 0,
                    "cohort_completed": 0,
                    "cohort_censored": 0,
                    "sample_sufficient": False,
                    "score_is_calibrated_probability": False,
                }
            )

        if data_reliability.startswith("LOW"):
            reasons.append(
                "Historical baselines are synthetic demo data; this score is a "
                "statistical indicator, not a calibrated production probability."
            )
        if not reasons:
            reasons.append("No usable prediction factors are available.")
        explanation = " ".join(reasons)
        factors = {
            "risk_level": risk_level,
            "breach_classification": breach_classification,
            "remaining_hours": _round(remaining_hours),
            "elapsed_hours": _round(elapsed_hours),
            "historical_estimate": _round(estimate, 4),
            "priority": priority,
            "workload_pressure": workload_pressure,
            "incident_context": evidence.get("incident_context", {"available": False}),
        }
        result = {
            "status": "ANALYZED"
            if breach_classification != "UNAVAILABLE"
            else "UNAVAILABLE",
            "grievance_id": grievance.grievance_id,
            "department": grievance.department,
            "category": grievance.category,
            "category_id": grievance.category_id,
            "submission_at": created_at,
            "sla_deadline": due_date,
            "elapsed_hours": _round(elapsed_hours),
            "remaining_hours": _round(remaining_hours),
            "predicted_resolution_hours": _round(predicted_resolution),
            "conditional_breach_estimate": _round(estimate, 4),
            "risk_score": _round(risk_score, 2),
            "risk_level": risk_level,
            "breach_classification": breach_classification,
            "cohort_level": cohort_level,
            "historical_sample_size": len(cohort),
            "historical_completed_count": sum(case.resolved for case in cohort),
            "historical_censored_count": sum(not case.resolved for case in cohort),
            "data_reliability": data_reliability,
            "prediction_method_version": METHOD_VERSION,
            "prediction_method": "CONDITIONAL_KAPLAN_MEIER_STATISTICAL_BASELINE",
            "explanation": explanation,
            "recommended_intervention": self._recommendation(
                risk_level, breach_classification, imminent
            ),
            "factors": factors,
            "evidence": evidence,
            "predicted_at": now,
            "alert_id": None,
        }
        prediction_row = self._persist_prediction(result)
        if breach_classification != "UNAVAILABLE":
            result["alert_id"] = self._record_alert(prediction_row, result)
        self.db.commit()
        return {**result, "prediction_id": prediction_row.id}

    @staticmethod
    def _recommendation(risk_level: str, breach_type: str, imminent: bool) -> str:
        if breach_type == "ACTUAL_BREACH":
            return "Escalate for immediate human review and record the operational reason; do not alter official grievance status automatically."
        if risk_level in {"HIGH", "CRITICAL"} or imminent:
            return "Contact the responsible department, verify blockers and available capacity, and agree a documented intervention before the deadline."
        if risk_level == "MEDIUM":
            return "Review required information and assignment readiness; monitor the deadline and update the citizen through the normal workflow."
        if risk_level == "UNKNOWN":
            return "Verify the SLA configuration and timestamps; retain normal human monitoring because evidence is insufficient."
        return "Continue normal case handling and refresh the prediction as status or workload changes."

    def _persist_prediction(self, result: dict) -> Agent5Prediction:
        try:
            bucket_minutes = max(
                5, int(os.getenv("AGENT5_PREDICTION_BUCKET_MINUTES", "30"))
            )
        except ValueError as exc:
            raise ValueError("AGENT5_PREDICTION_BUCKET_MINUTES must be an integer.") from exc
        bucket = int(result["predicted_at"].timestamp() // (bucket_minutes * 60))
        deadline_key = (
            result["sla_deadline"].isoformat()
            if result["sla_deadline"] is not None
            else "NO_DEADLINE"
        )
        key = (
            f"{result['grievance_id']}|{deadline_key}|"
            f"{result['prediction_method_version']}|{bucket}"
        )[:160]
        row = (
            self.db.query(Agent5Prediction)
            .filter(Agent5Prediction.prediction_key == key)
            .first()
        )
        values = {
            "department": result["department"],
            "category": result["category"],
            "category_id": result["category_id"],
            "submission_at": result["submission_at"],
            "sla_deadline": result["sla_deadline"],
            "elapsed_hours": result["elapsed_hours"],
            "remaining_hours": result["remaining_hours"],
            "predicted_resolution_hours": result["predicted_resolution_hours"],
            "conditional_breach_estimate": result["conditional_breach_estimate"],
            "risk_score": result["risk_score"],
            "risk_score_type": "STATISTICAL_ESTIMATE_NOT_CALIBRATED",
            "risk_level": result["risk_level"],
            "breach_classification": result["breach_classification"],
            "cohort_level": result["cohort_level"],
            "historical_sample_size": result["historical_sample_size"],
            "historical_completed_count": result["historical_completed_count"],
            "historical_censored_count": result["historical_censored_count"],
            "data_reliability": result["data_reliability"],
            "prediction_method_version": result["prediction_method_version"],
            "prediction_method": result["prediction_method"],
            "explanation": result["explanation"],
            "recommended_intervention": result["recommended_intervention"],
            "factors_json": result["factors"],
            "evidence_json": result["evidence"],
            "predicted_at": result["predicted_at"].replace(tzinfo=None),
        }
        if row is None:
            row = Agent5Prediction(
                grievance_id=result["grievance_id"],
                prediction_key=key,
                **values,
            )
            try:
                with self.db.begin_nested():
                    self.db.add(row)
                    self.db.flush()
                return row
            except IntegrityError:
                row = (
                    self.db.query(Agent5Prediction)
                    .filter(Agent5Prediction.prediction_key == key)
                    .first()
                )
                if row is None:
                    raise
        for name, value in values.items():
            setattr(row, name, value)
        self.db.flush()
        return row

    @staticmethod
    def _serialize_prediction_result(result: dict) -> dict:
        return {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in result.items()
            if key != "alert_id" or value is not None
        }

    def run_monitoring(self, department: str | None = None) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        owner = str(uuid.uuid4())
        if not self._acquire_monitor_lock(owner):
            return {"status": "SKIPPED_LOCKED", "considered": 0, "failed": 0}
        considered = predicted = failed = alerts = 0
        try:
            try:
                batch_size = max(
                    1, min(2000, int(os.getenv("AGENT5_MONITOR_BATCH_SIZE", "200")))
                )
                refresh_seconds = max(
                    0, int(os.getenv("AGENT5_MONITOR_REFRESH_SECONDS", "300"))
                )
            except ValueError as exc:
                raise ValueError(
                    "Agent 5 monitor batch and refresh settings must be integers."
                ) from exc
            latest_prediction = func.max(Agent5Prediction.predicted_at)
            refresh_cutoff = utc_now().replace(tzinfo=None) - timedelta(
                seconds=refresh_seconds
            )
            candidate_query = (
                self.db.query(Grievance.grievance_id)
                    .outerjoin(
                        Agent5Prediction,
                        and_(
                            Agent5Prediction.grievance_id == Grievance.grievance_id,
                            Agent5Prediction.prediction_method_version == METHOD_VERSION,
                        ),
                    )
                    .filter(func.lower(Grievance.status).notin_(COMPLETED_STATUSES))
                    .group_by(Grievance.grievance_id, Grievance.created_at)
                    .having(
                        or_(
                            latest_prediction.is_(None),
                            latest_prediction < refresh_cutoff,
                        )
                    )
                    .order_by(
                        latest_prediction.asc().nulls_first(),
                        Grievance.created_at.asc(),
                    )
            )
            if department is not None:
                candidate_query = candidate_query.filter(
                    Grievance.department == department
                )
            ids = [
                row[0] for row in candidate_query.limit(batch_size).all()
            ]
            for grievance_id in ids:
                considered += 1
                try:
                    result = self.predict_grievance(grievance_id)
                    if result["status"] == "UNAVAILABLE":
                        failed += 1
                    else:
                        predicted += 1
                        alerts += int(bool(result.get("alert_id")))
                except Exception as exc:
                    self.db.rollback()
                    failed += 1
                    LOGGER.error(
                        "Agent 5 prediction failed for a grievance (%s).",
                        type(exc).__name__,
                    )
            try:
                self.department_insights(department)
                self.recurrence_insights(department)
            except Exception as exc:
                LOGGER.error(
                    "Agent 5 insight refresh failed (%s).", type(exc).__name__
                )
            return {
                "status": "COMPLETED",
                "considered": considered,
                "predicted": predicted,
                "alerts_created_or_updated": alerts,
                "failed": failed,
                "completed_at": utc_now().isoformat(),
            }
        finally:
            self._release_monitor_lock(owner)

    def _acquire_monitor_lock(self, owner: str) -> bool:
        row = self.db.get(Agent5MonitorLock, MONITOR_LOCK_ID)
        if row is None:
            try:
                self.db.add(Agent5MonitorLock(id=MONITOR_LOCK_ID))
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
        now = utc_now().replace(tzinfo=None)
        try:
            lock_seconds = max(
                300, int(os.getenv("AGENT5_MONITOR_LOCK_SECONDS", "900"))
            )
        except ValueError as exc:
            raise ValueError("AGENT5_MONITOR_LOCK_SECONDS must be an integer.") from exc
        lease_until = now + timedelta(seconds=lock_seconds)
        changed = (
            self.db.query(Agent5MonitorLock)
            .filter(
                Agent5MonitorLock.id == MONITOR_LOCK_ID,
                or_(
                    Agent5MonitorLock.lease_until.is_(None),
                    Agent5MonitorLock.lease_until <= now,
                ),
            )
            .update(
                {"lease_owner": owner, "lease_until": lease_until},
                synchronize_session=False,
            )
        )
        self.db.commit()
        return changed == 1

    def _release_monitor_lock(self, owner: str) -> None:
        try:
            self.db.query(Agent5MonitorLock).filter(
                Agent5MonitorLock.id == MONITOR_LOCK_ID,
                Agent5MonitorLock.lease_owner == owner,
            ).update(
                {"lease_owner": None, "lease_until": None},
                synchronize_session=False,
            )
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            LOGGER.error("Agent 5 monitor lock release failed (%s).", type(exc).__name__)

    def _latest_predictions(
        self,
        department: str | None = None,
        grievance_id: str | None = None,
        limit: int = 100,
    ) -> list[Agent5Prediction]:
        query = self.db.query(Agent5Prediction).join(
            Grievance, Grievance.grievance_id == Agent5Prediction.grievance_id
        )
        if department is not None:
            query = query.filter(Grievance.department == department)
        if grievance_id:
            query = query.filter(Agent5Prediction.grievance_id == grievance_id)
        query = query.filter(
            func.lower(Grievance.status).notin_(COMPLETED_STATUSES)
        ).order_by(Agent5Prediction.predicted_at.desc())
        latest: dict[str, Agent5Prediction] = {}
        for row in query.limit(2000).all():
            latest.setdefault(row.grievance_id, row)
        rows = list(latest.values())
        rows.sort(
            key=lambda item: (
                -RISK_ORDER.get(item.risk_level, -1),
                item.remaining_hours if item.remaining_hours is not None else math.inf,
            )
        )
        return rows[:limit]

    def list_predictions(
        self, department: str | None = None, limit: int = 100
    ) -> list[dict]:
        return [
            self._serialize_prediction(row)
            for row in self._latest_predictions(department=department, limit=limit)
        ]

    def get_prediction(self, grievance_id: str, department: str | None = None) -> dict | None:
        rows = self._latest_predictions(
            department=department, grievance_id=grievance_id, limit=1
        )
        return self._serialize_prediction(rows[0]) if rows else None

    def list_alerts(
        self,
        department: str | None = None,
        limit: int = 100,
        unacknowledged_only: bool = False,
    ) -> list[dict]:
        query = self.db.query(Agent5EscalationAlert)
        if department is not None:
            query = query.join(
                Grievance,
                Grievance.grievance_id == Agent5EscalationAlert.grievance_id,
            ).filter(Grievance.department == department)
        if unacknowledged_only:
            query = query.filter(Agent5EscalationAlert.acknowledged_at.is_(None))
        rows = (
            query.order_by(Agent5EscalationAlert.created_at.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_alert(row) for row in rows]

    def alert_details(
        self, alert_id: str, department: str | None = None
    ) -> dict | None:
        query = self.db.query(Agent5EscalationAlert).join(
            Grievance,
            Grievance.grievance_id == Agent5EscalationAlert.grievance_id,
        ).filter(Agent5EscalationAlert.id == alert_id)
        if department is not None:
            query = query.filter(Grievance.department == department)
        alert = query.first()
        if alert is None:
            return None
        result = self._serialize_alert(alert)
        result["history"] = [
            {
                "event_type": event.event_type,
                "delivery_status": event.delivery_status,
                "note": event.note,
                "created_at": event.created_at.isoformat(),
            }
            for event in self.db.query(Agent5AlertEvent)
            .filter(Agent5AlertEvent.alert_id == alert.id)
            .order_by(Agent5AlertEvent.created_at.asc())
            .all()
        ]
        return result

    def acknowledge_alert(
        self, alert_id: str, officer_id: str, note: str | None = None
    ) -> dict:
        alert = (
            self.db.query(Agent5EscalationAlert, Grievance.department)
            .join(
                Grievance,
                Grievance.grievance_id == Agent5EscalationAlert.grievance_id,
            )
            .filter(Agent5EscalationAlert.id == alert_id)
            .first()
        )
        if alert is None:
            raise LookupError("Escalation alert not found.")
        alert, current_department = alert
        officer = self.db.get(Officer, officer_id)
        if officer is None:
            raise PermissionError("Officer account is unavailable.")
        role = (officer.role or "").casefold()
        if role != "admin" and (
            not officer.department
            or (current_department or "").casefold() != officer.department.casefold()
        ):
            raise PermissionError("Officer is not authorized for this department alert.")
        if alert.acknowledged_at is None:
            alert.acknowledged_at = utc_now().replace(tzinfo=None)
            alert.acknowledged_by = officer_id
            self.db.add(
                Agent5AlertEvent(
                    alert_id=alert.id,
                    event_type="ACKNOWLEDGED",
                    actor_id=officer_id,
                    delivery_status=alert.delivery_status,
                    note=(note or "").strip()
                    or "Acknowledged by an authorized department officer.",
                )
            )
            self.db.commit()
            self.db.refresh(alert)
        return self._serialize_alert(alert)

    @staticmethod
    def _broad_incident_location(incident: Incident) -> str | None:
        details = incident.location_json if isinstance(incident.location_json, dict) else {}
        for key in ("area", "locality", "ward", "taluka", "district"):
            value = details.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
        return None

    def recurrence_insights(
        self, department: str | None = None, window_days: int = 90
    ) -> dict:
        historical = self.historical.recurrence_patterns(window_days)
        if department is not None:
            historical = [
                item for item in historical if item["department"] == department
            ]
        incidents = (
            self.db.query(Incident)
            .join(
                IncidentGrievance,
                IncidentGrievance.incident_id == Incident.id,
            )
            .filter(IncidentGrievance.active.is_(True))
            .all()
        )
        unique_incidents = {incident.id: incident for incident in incidents}
        groups: dict[tuple[str, str, str], dict[str, Incident]] = defaultdict(dict)
        for incident in unique_incidents.values():
            location = self._broad_incident_location(incident)
            if not location or not incident.category or not incident.department:
                continue
            if department is not None and incident.department != department:
                continue
            key = (incident.category, incident.department, location.casefold())
            groups[key][incident.incident_id] = incident

        now = utc_now()
        current_start = now - timedelta(days=window_days)
        previous_start = current_start - timedelta(days=window_days)
        live_patterns = []
        for (category, department_name, location_key), rows in groups.items():
            distinct = list(rows.values())
            if len(distinct) < 2:
                continue
            current_count = sum(
                as_utc(row.created_at) is not None
                and as_utc(row.created_at) >= current_start
                for row in distinct
            )
            previous_count = sum(
                as_utc(row.created_at) is not None
                and previous_start <= as_utc(row.created_at) < current_start
                for row in distinct
            )
            if current_count + previous_count < 2:
                continue
            resolved_count = sum(
                (row.incident_status or "").upper() in {"RESOLVED", "CLOSED"}
                for row in distinct
            )
            display_location = next(
                (
                    self._broad_incident_location(row)
                    for row in distinct
                    if self._broad_incident_location(row)
                ),
                location_key,
            )
            live_patterns.append(
                {
                    "source": "AGENT4_DISTINCT_INCIDENTS",
                    "category": category,
                    "department": department_name,
                    "location_level": "broad_locality",
                    "location": display_location,
                    "observation_start": previous_start.isoformat(),
                    "observation_end": now.isoformat(),
                    "window_days": window_days,
                    "current_period_incidents": current_count,
                    "previous_period_incidents": previous_count,
                    "distinct_incidents": len(distinct),
                    "resolved_incidents": resolved_count,
                    "duplicate_reports_collapsed": True,
                    "trend": "INCREASING"
                    if current_count > previous_count
                    else "STABLE_OR_DECREASING",
                    "confidence": "OBSERVED_REPEATED_INCIDENTS"
                    if len(distinct) >= 3
                    else "LOW_SAMPLE",
                    "evidence": (
                        "Counts distinct Agent 4 root incident references; multiple reports "
                        "associated with one incident are counted once."
                    ),
                    "recommended_attention": (
                        "Review prior incident resolution and validate whether preventive "
                        "maintenance or a systemic correction is needed."
                        if resolved_count
                        else "Review the repeated incident pattern and confirm whether the "
                        "current incidents share a systemic cause."
                    ),
                }
            )
        live_patterns.sort(
            key=lambda item: (
                item["distinct_incidents"],
                item["current_period_incidents"] - item["previous_period_incidents"],
            ),
            reverse=True,
        )
        return {
            "window_days": window_days,
            "live_distinct_incidents": live_patterns[:50],
            "historical_report_patterns": historical[:50],
            "limitations": [
                "Historical synthetic rows have no incident references; their report counts cannot be deduplicated into distinct events.",
                "Live recurrence uses Agent 4 root incident IDs and broad locality fields; a multi-citizen active incident is counted once.",
                "Observed recurrence is evidence for review, not certainty of a future recurrence.",
            ],
        }

    def department_insights(self, department: str | None = None) -> list[dict]:
        report = self.historical_report(department)
        predictions = self._latest_predictions(department=department, limit=2000)
        open_rows_query = self.db.query(Grievance).filter(
            func.lower(Grievance.status).notin_(COMPLETED_STATUSES)
        )
        if department is not None:
            open_rows_query = open_rows_query.filter(Grievance.department == department)
        open_rows = open_rows_query.all()
        predictions_by_department: dict[str, list[Agent5Prediction]] = defaultdict(list)
        for prediction in predictions:
            predictions_by_department[prediction.department or "UNASSIGNED"].append(
                prediction
            )
        open_by_department = Counter(row.department or "UNASSIGNED" for row in open_rows)
        alert_query = self.db.query(Agent5EscalationAlert)
        if department is not None:
            alert_query = alert_query.join(
                Grievance,
                Grievance.grievance_id == Agent5EscalationAlert.grievance_id,
            ).filter(Grievance.department == department)
        alert_rows = alert_query.all()
        alerts_by_department = Counter(row.department or "UNASSIGNED" for row in alert_rows)

        insights = []
        for historical in report["departments"]:
            name = historical["department"]
            active = predictions_by_department.get(name, [])
            counts = Counter(item.risk_level for item in active)
            compliance = historical["sla_compliance_percent"]
            sufficient = historical["eligible_resolved"] >= self.historical.min_completed_sample
            if sufficient and compliance is not None and compliance < 70:
                finding = (
                    f"{name} recorded {compliance:.1f}% historical SLA compliance "
                    f"({historical['resolved_within_sla']}/"
                    f"{historical['eligible_resolved']} eligible completed cases)."
                )
            elif sufficient:
                finding = (
                    f"{name} recorded {compliance:.1f}% historical SLA compliance "
                    f"across {historical['eligible_resolved']} eligible completed cases."
                )
            else:
                finding = (
                    f"{name} has only {historical['eligible_resolved']} eligible completed "
                    "historical cases; performance estimates are low-sample."
                )
            if open_by_department[name]:
                finding += (
                    f" Current open backlog: {open_by_department[name]}; "
                    f"{counts.get('HIGH', 0)} high and {counts.get('CRITICAL', 0)} "
                    "critical risk predictions."
                )
            insights.append(
                {
                    "department": name,
                    "historical_sla_compliance_percent": compliance,
                    "historical_denominator": historical["eligible_resolved"],
                    "historical_sample_sufficient": sufficient,
                    "average_resolution_hours": historical[
                        "average_resolution_hours"
                    ],
                    "median_resolution_hours": historical[
                        "median_resolution_hours"
                    ],
                    "p75_resolution_hours": historical["p75_resolution_hours"],
                    "p90_resolution_hours": historical["p90_resolution_hours"],
                    "open_grievances": open_by_department[name],
                    "predicted_breaches": sum(
                        row.breach_classification == "PREDICTED_BREACH"
                        for row in active
                    ),
                    "imminent_breaches": sum(
                        row.breach_classification == "IMMINENT_BREACH"
                        for row in active
                    ),
                    "actual_breaches": sum(
                        row.breach_classification == "ACTUAL_BREACH"
                        for row in active
                    ),
                    "high_risk": counts.get("HIGH", 0),
                    "critical_risk": counts.get("CRITICAL", 0),
                    "pending_escalation_alerts": alerts_by_department[name],
                    "observation_period": {
                        "start": report["quality"].get("data_cutoff"),
                        "source": report["source"],
                    },
                    "data_origin": report["quality"].get("data_origin", []),
                    "confidence": "SYNTHETIC_HISTORICAL_LOW"
                    if sufficient
                    else "LOW_SAMPLE",
                    "finding": finding,
                    "recommended_action": (
                        "Review assignment capacity, category-specific workflow blockers "
                        "and upcoming deadlines; verify every intervention with an officer."
                    ),
                }
            )
        return sorted(
            insights,
            key=lambda row: (
                row["critical_risk"],
                row["high_risk"],
                row["open_grievances"],
            ),
            reverse=True,
        )

    def monitor_dashboard(self, department: str | None = None) -> dict:
        predictions = self.list_predictions(department=department, limit=100)
        alerts = self.list_alerts(department=department, limit=100)
        recurrence = self.recurrence_insights(department=department)
        insights = self.department_insights(department=department)
        counts = Counter(item["risk_level"] for item in predictions)
        breaches = Counter(item["breach_classification"] for item in predictions)
        return {
            "generated_at": utc_now().isoformat(),
            "method_version": METHOD_VERSION,
            "historical": self.historical_report(department),
            "summary": {
                "predictions": len(predictions),
                "low": counts.get("LOW", 0),
                "medium": counts.get("MEDIUM", 0),
                "high": counts.get("HIGH", 0),
                "critical": counts.get("CRITICAL", 0),
                "unknown": counts.get("UNKNOWN", 0),
                "predicted_breaches": breaches.get("PREDICTED_BREACH", 0),
                "imminent_breaches": breaches.get("IMMINENT_BREACH", 0),
                "actual_breaches": breaches.get("ACTUAL_BREACH", 0),
                "unacknowledged_alerts": sum(
                    not item["acknowledged"] for item in alerts
                ),
            },
            "predictions": predictions,
            "escalations": alerts,
            "recurrence": recurrence,
            "department_insights": insights,
            "limitations": [
                "Historical data is synthetic demo data; it is not government performance evidence.",
                "Conditional estimates use Kaplan-Meier with right censoring at the dataset's latest observed timestamp and assume non-informative censoring.",
                "Risk indicators are not calibrated production probabilities.",
                "No email/SMS provider is configured; alerts are persisted and shown in the authorized dashboard only.",
            ],
        }

