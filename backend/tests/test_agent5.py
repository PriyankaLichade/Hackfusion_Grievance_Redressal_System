import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.agent5_api import router as agent5_router
from app.auth import create_token, get_db
from app.db.base import Base
from app.models.auth import Citizen, Officer
from app.models.grievance import Grievance
from app.models.incident import Incident, IncidentGrievance
from app.models.prediction import (
    Agent5AlertEvent,
    Agent5EscalationAlert,
    Agent5Prediction,
)
from app.agents.predictive.historical import (
    HistoricalAnalyzer,
    HistoricalCase,
    METHOD_VERSION,
)
from app.agents.predictive.service import Agent5Service, utc_now


class Agent5Tests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(
            bind=self.engine, expire_on_commit=False
        )
        self.db = self.session_factory()
        self.history = HistoricalAnalyzer()
        self.reference_case = self.history.records[0]
        self.now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
        self.citizen_id = "agent5-citizen"
        self.db.add(
            Citizen(
                id=self.citizen_id,
                name="Test Citizen",
                email="agent5-citizen@example.test",
                password_hash="unused",
            )
        )
        self.officer_id = "agent5-officer"
        self.db.add(
            Officer(
                id=self.officer_id,
                name="Test Officer",
                email="agent5-officer@example.test",
                password_hash="unused",
                department=self.reference_case.department,
                role="supervisor",
            )
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def add_grievance(
        self,
        grievance_id="GRV-AGENT5-0001",
        *,
        department=None,
        status="Submitted",
        due_date=None,
    ):
        case = self.reference_case
        grievance = Grievance(
            grievance_id=grievance_id,
            citizen_id=self.citizen_id,
            original_complaint="test complaint; not exposed in predictions",
            category_id=case.category_id,
            category=case.category,
            department=department or case.department,
            policy_version="V1",
            status=status,
            created_at=self.now - timedelta(days=10),
            due_date=due_date or self.now - timedelta(hours=1),
            structured_json={},
            handoff_json={},
            status_history_json=[{"status": status}],
        )
        self.db.add(grievance)
        self.db.commit()
        return grievance

    def service(self):
        return Agent5Service(self.db, historical=self.history)

    def test_real_history_quality_uses_completed_case_denominator(self):
        report = self.history.report()
        self.assertEqual(report["quality"]["total_records"], 800)
        self.assertEqual(len(self.history.records), 673)
        self.assertEqual(report["quality"]["valid_creation_timestamps"], 800)
        self.assertEqual(report["quality"]["excluded_counts"]["privacy_restricted_record"], 127)
        self.assertEqual(report["quality"]["excluded_counts"]["sensitive_record"], 127)
        self.assertEqual(report["quality"]["excluded_counts"]["identity_hiding_record"], 127)
        self.assertEqual(report["overall"]["eligible_resolved"], 435)
        self.assertEqual(report["overall"]["resolved_within_sla"], 161)
        self.assertEqual(report["quality"]["excluded_counts"]["not_completed_for_resolution_compliance"], 238)
        self.assertEqual(report["quality"]["data_origin"], ["SYNTHETIC_DEMO"])
        self.assertTrue(report["quality"]["synthetic_demo_only"])

    def test_kaplan_meier_estimate_respects_right_censored_case(self):
        analyzer = HistoricalAnalyzer(min_cohort_sample=2, min_completed_sample=1)
        created = datetime(2020, 1, 1, tzinfo=timezone.utc)
        base = dict(
            category_id="A",
            category="Roads",
            department_id="D",
            department="Public Works",
            locality=None,
            status="Resolved",
            created_at=created,
            sla_hours=20.0,
            data_origin="SYNTHETIC_DEMO",
        )
        cases = [
            HistoricalCase(
                grievance_id="resolved",
                observed_hours=10.0,
                resolved=True,
                resolution_hours=10.0,
                **base,
            ),
            HistoricalCase(
                grievance_id="censored",
                observed_hours=20.0,
                resolved=False,
                resolution_hours=None,
                **base,
            ),
        ]

        estimate = analyzer.conditional_breach_estimate(cases, 0, 20)

        self.assertEqual(estimate, 0.5)

    def test_overdue_prediction_and_alert_are_idempotent_and_acknowledgeable(self):
        self.add_grievance()
        service = self.service()

        first = service.predict_grievance("GRV-AGENT5-0001", now=self.now)
        second = service.predict_grievance("GRV-AGENT5-0001", now=self.now)

        self.assertEqual(first["breach_classification"], "ACTUAL_BREACH")
        self.assertEqual(first["risk_level"], "CRITICAL")
        self.assertEqual(first["status"], "ANALYZED")
        self.assertEqual(first["prediction_id"], second["prediction_id"])
        self.assertEqual(self.db.query(Grievance).one().status, "Submitted")
        self.assertEqual(self.db.query(Agent5Prediction).count(), 1)
        self.assertEqual(self.db.query(Agent5EscalationAlert).count(), 1)
        alert = self.db.query(Agent5EscalationAlert).one()
        service.acknowledge_alert(alert.id, self.officer_id, "Reviewed for action.")
        self.db.refresh(alert)
        self.assertIsNotNone(alert.acknowledged_at)
        event = self.db.query(Agent5AlertEvent).filter_by(event_type="ACKNOWLEDGED").one()
        self.assertEqual(event.note, "Reviewed for action.")

    def test_completed_grievances_are_not_predicted_or_changed(self):
        grievance = self.add_grievance(
            status="Resolved",
            due_date=self.now - timedelta(days=1),
        )

        result = self.service().predict_grievance(grievance.grievance_id, now=self.now)

        self.assertEqual(result["status"], "NOT_ACTIVE")
        self.assertEqual(self.db.query(Agent5Prediction).count(), 0)
        self.assertEqual(self.db.query(Grievance).one().status, "Resolved")

    def test_monitoring_isolates_a_failed_grievance_and_continues(self):
        first_id = "GRV-AGENT5-FAIL"
        second_id = "GRV-AGENT5-OK"
        self.add_grievance(grievance_id=first_id)
        self.add_grievance(
            grievance_id=second_id,
            due_date=self.now + timedelta(days=1),
        )
        predict = Agent5Service.predict_grievance

        def fail_one(service, grievance_id, *args, **kwargs):
            if grievance_id == first_id:
                raise RuntimeError("simulated per-grievance failure")
            return predict(service, grievance_id, *args, **kwargs)

        with patch.object(Agent5Service, "predict_grievance", fail_one):
            result = self.service().run_monitoring(self.reference_case.department)

        self.assertEqual(result["considered"], 2)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["predicted"], 1)
        self.assertEqual(self.db.query(Agent5Prediction).count(), 1)

    def test_monitor_lease_allows_only_one_concurrent_owner(self):
        service = self.service()

        self.assertTrue(service._acquire_monitor_lock("owner-one"))
        self.assertFalse(service._acquire_monitor_lock("owner-two"))
        service._release_monitor_lock("owner-one")
        self.assertTrue(service._acquire_monitor_lock("owner-two"))
        service._release_monitor_lock("owner-two")

    def test_monitoring_batches_and_prioritizes_unanalyzed_grievances(self):
        previous_batch_size = os.environ.get("AGENT5_MONITOR_BATCH_SIZE")
        previous_refresh = os.environ.get("AGENT5_MONITOR_REFRESH_SECONDS")
        os.environ["AGENT5_MONITOR_BATCH_SIZE"] = "2"
        os.environ["AGENT5_MONITOR_REFRESH_SECONDS"] = "3600"
        try:
            for index in range(3):
                self.add_grievance(
                    grievance_id=f"GRV-AGENT5-BATCH-{index}",
                    due_date=self.now + timedelta(days=1),
                )

            first = self.service().run_monitoring(self.reference_case.department)
            self.db.expire_all()
            second = self.service().run_monitoring(self.reference_case.department)

            self.assertEqual(first["considered"], 2)
            self.assertEqual(second["considered"], 1)
            self.assertEqual(self.db.query(Agent5Prediction).count(), 3)
        finally:
            if previous_batch_size is None:
                os.environ.pop("AGENT5_MONITOR_BATCH_SIZE", None)
            else:
                os.environ["AGENT5_MONITOR_BATCH_SIZE"] = previous_batch_size
            if previous_refresh is None:
                os.environ.pop("AGENT5_MONITOR_REFRESH_SECONDS", None)
            else:
                os.environ["AGENT5_MONITOR_REFRESH_SECONDS"] = previous_refresh

    def test_monitoring_rebuilds_predictions_from_an_older_method_version(self):
        grievance = self.add_grievance()
        self.db.add(
            Agent5Prediction(
                grievance_id=grievance.grievance_id,
                prediction_key="legacy-prediction-key",
                prediction_method_version="agent5-kaplan-meier-baseline-v1",
                prediction_method="LEGACY",
                explanation="Legacy baseline.",
                predicted_at=utc_now().replace(tzinfo=None),
            )
        )
        self.db.commit()

        result = self.service().run_monitoring(self.reference_case.department)

        self.assertEqual(result["considered"], 1)
        self.assertEqual(
            self.db.query(Agent5Prediction)
            .filter_by(prediction_method_version=METHOD_VERSION)
            .count(),
            1,
        )

    def test_officer_api_scopes_grievances_and_requires_officer_role(self):
        self.add_grievance(department="Another Department")
        app = FastAPI()
        app.include_router(agent5_router)
        app.dependency_overrides[get_db] = lambda: self.db
        client = TestClient(app)
        officer_token = create_token(self.officer_id, "officer")
        citizen_token = create_token(self.citizen_id, "citizen")

        denied = client.get(
            "/agent5/monitor",
            headers={"Authorization": f"Bearer {citizen_token}"},
        )
        out_of_scope = client.post(
            "/agent5/analyze/GRV-AGENT5-0001",
            headers={"Authorization": f"Bearer {officer_token}"},
        )
        allowed = client.get(
            "/agent5/monitor",
            headers={"Authorization": f"Bearer {officer_token}"},
        )

        self.assertEqual(denied.status_code, 403)
        self.assertEqual(out_of_scope.status_code, 404)
        self.assertEqual(allowed.status_code, 200)
        scoped_history = allowed.json()["historical"]
        self.assertTrue(scoped_history["quality"]["synthetic_demo_only"])
        self.assertLess(scoped_history["quality"]["total_records"], 800)
        self.assertEqual(
            scoped_history["overall"]["eligible_resolved"],
            scoped_history["quality"]["eligible_completed_cases"],
        )

    def test_live_recurrence_counts_agent4_root_incidents_not_associated_reports(self):
        now = utc_now().replace(tzinfo=None)
        for incident_index in range(2):
            incident = Incident(
                incident_id=f"INC-AGENT5-{incident_index}",
                title="Road issue",
                normalized_issue_description="Recurring road damage",
                category="Roads",
                department=self.reference_case.department,
                incident_status="OPEN",
                location_json={"area": "Ward 8"},
                created_at=now - timedelta(days=incident_index + 1),
            )
            self.db.add(incident)
            self.db.flush()
            for report_index in range(2):
                grievance = self.add_grievance(
                    grievance_id=f"GRV-AGENT5-INC-{incident_index}-{report_index}",
                    department=self.reference_case.department,
                    due_date=self.now + timedelta(days=1),
                )
                self.db.add(
                    IncidentGrievance(
                        incident_id=incident.id,
                        grievance_id=grievance.grievance_id,
                        association_type="ROOT_REPORT"
                        if report_index == 0
                        else "RELATED_REPORT",
                        active=True,
                    )
                )
            self.db.commit()

        result = self.service().recurrence_insights(
            self.reference_case.department, window_days=90
        )

        pattern = next(
            item
            for item in result["live_distinct_incidents"]
            if item["category"] == "Roads" and item["location"] == "Ward 8"
        )
        self.assertEqual(pattern["distinct_incidents"], 2)
        self.assertEqual(pattern["current_period_incidents"], 2)
        self.assertTrue(pattern["duplicate_reports_collapsed"])


if __name__ == "__main__":
    unittest.main()
