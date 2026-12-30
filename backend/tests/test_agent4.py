import math
import os
import sys
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.db.base import Base
from app.agent4_api import router as agent4_router
from app.api import router as grievance_router
from app.auth import create_token, get_db
from app.models.auth import Citizen, Officer
from app.models.grievance import AgentDecision, Grievance
from app.models.incident import (
    Incident,
    IncidentAssociationHistory,
    IncidentGrievance,
    IncidentStatusPropagation,
    NotificationInbox,
    NotificationOutbox,
)
from app.agents.incident_detection.service import (
    Agent4Service,
    haversine_distance_meters,
)


class Agent4LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.session_factory()
        self.citizen_ids = [f"citizen-{index}" for index in range(3)]
        for index, citizen_id in enumerate(self.citizen_ids):
            self.db.add(
                Citizen(
                    id=citizen_id,
                    name=f"Citizen {index}",
                    email=f"citizen{index}@example.test",
                    password_hash="unused",
                )
            )
        self.db.commit()
        self.officer_id = "officer-1"
        self.db.add(
            Officer(
                id=self.officer_id,
                name="Officer",
                email="officer@example.test",
                password_hash="unused",
            )
        )
        self.db.commit()
        self.encoder = self.encode_by_issue

    def tearDown(self):
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    @staticmethod
    def encode_by_issue(texts):
        vectors = []
        for text in texts:
            normalized = text.casefold()
            if any(word in normalized for word in ("streetlight", "street light", "दिवा")):
                index = 1
            elif any(word in normalized for word in ("drain", "नाली", "गटार")):
                index = 0
            elif any(word in normalized for word in ("water", "पाणी", "पानी")):
                index = 2
            else:
                index = 3
            vector = np.zeros(768, dtype=np.float32)
            vector[index] = 1
            vectors.append(vector)
        return np.asarray(vectors)

    def grievance(
        self,
        index,
        complaint,
        *,
        category_id="DRAIN",
        category="Drainage",
        subcategory="Blockage",
        location="Market Road",
        created_at=None,
        details=None,
    ):
        grievance = Grievance(
            grievance_id=f"GRV-2026-{index:05d}",
            citizen_id=self.citizen_ids[index % len(self.citizen_ids)],
            original_complaint=complaint,
            category_id=category_id,
            category=category,
            subcategory=subcategory,
            location=location,
            department="Public Works",
            status="Submitted",
            structured_json={
                "extracted": {
                    "location_details": details
                    or {"area": "Market Road", "street": "Market Road", "district": "Pune"},
                }
            },
            status_history_json=[{"status": "Submitted"}],
            created_at=created_at or datetime.utcnow(),
        )
        self.db.add(grievance)
        self.db.commit()
        return grievance

    def service(self):
        return Agent4Service(self.db, embedding_encoder=self.encoder)

    def test_related_complaints_keep_independent_grievance_records(self):
        first = self.grievance(1, "Drain blocked at Market Road")
        second = self.grievance(2, "नाली जाम है Market Road पर")
        service = self.service()

        first_result = service.process_grievance(first.grievance_id)
        second_result = service.process_grievance(second.grievance_id)

        self.assertEqual(first_result["status"], "NO_MATCH")
        self.assertEqual(second_result["status"], "ASSOCIATED")
        self.assertEqual(first_result["incident_id"], second_result["incident_id"])
        self.assertEqual(self.db.query(Grievance).count(), 2)
        self.assertEqual(
            self.db.get(Grievance, first.id).original_complaint,
            "Drain blocked at Market Road",
        )
        self.assertEqual(
            self.db.get(Grievance, second.id).original_complaint,
            "नाली जाम है Market Road पर",
        )
        active = self.db.query(IncidentGrievance).filter_by(active=True).all()
        self.assertEqual({row.grievance_id for row in active}, {first.grievance_id, second.grievance_id})

    def test_same_location_different_issue_is_not_grouped(self):
        first = self.grievance(1, "Drain blocked at Market Road")
        second = self.grievance(
            2,
            "Streetlights are not working at Market Road",
            category_id="LIGHT",
            category="Streetlight",
            subcategory="Outage",
        )
        service = self.service()

        one = service.process_grievance(first.grievance_id)
        two = service.process_grievance(second.grievance_id)

        self.assertNotEqual(one["incident_id"], two["incident_id"])
        self.assertFalse(two.get("review_required"))

    def test_embedding_failure_retains_grievance_and_reports_detection_unavailable(self):
        grievance = self.grievance(1, "Drain blocked at Market Road")
        service = Agent4Service(
            self.db,
            embedding_encoder=lambda _texts: (_ for _ in ()).throw(RuntimeError("model unavailable")),
        )

        result = service.process_grievance(grievance.grievance_id)

        self.assertEqual(result["status"], "DETECTION_UNAVAILABLE")
        self.assertIsNotNone(self.db.get(Grievance, grievance.id))
        self.assertEqual(self.db.query(IncidentGrievance).count(), 0)

    def test_medium_match_stays_separate_until_officer_approval(self):
        first = self.grievance(
            1,
            "Drain blocked near the market",
            details={"ward": "8", "district": "Pune"},
        )
        second = self.grievance(
            2,
            "Drain clogged near the market",
            details={"ward": "8", "district": "Pune"},
        )
        service = self.service()

        first_result = service.process_grievance(first.grievance_id)
        second_result = service.process_grievance(second.grievance_id)

        self.assertEqual(first_result["status"], "NO_MATCH")
        self.assertEqual(second_result["status"], "REVIEW_REQUIRED")
        self.assertNotEqual(first_result["incident_id"], second_result["incident_id"])
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter_by(grievance_id=second.grievance_id, active=True)
            .count(),
            1,
        )
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter_by(grievance_id=second.grievance_id, association_status="PENDING_REVIEW")
            .count(),
            1,
        )

        service.associate_grievance(
            first_result["incident_id"],
            second.grievance_id,
            "officer-1",
            "Verified same ward and report details",
        )
        self.db.expire_all()
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter_by(grievance_id=second.grievance_id, active=True)
            .count(),
            1,
        )
        self.assertEqual(
            self.db.get(Grievance, second.id).original_complaint,
            "Drain clogged near the market",
        )
        service.remove_association(
            first_result["incident_id"],
            second.grievance_id,
            "officer-1",
            "Officer verified this was a separate issue",
        )
        self.db.expire_all()
        self.assertIsNotNone(self.db.get(Grievance, second.id))
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter_by(grievance_id=second.grievance_id, active=True)
            .count(),
            0,
        )
        self.assertTrue(
            any(
                row.action == "REMOVED"
                for row in self.db.query(IncidentAssociationHistory)
                .filter_by(grievance_id=second.grievance_id)
                .all()
            )
        )

    def test_marathi_report_can_join_english_root(self):
        first = self.grievance(1, "Drain blocked near the main market")
        second = self.grievance(2, "मुख्य बाजाराजवळ गटार तुंबले आहे")
        result_one = self.service().process_grievance(first.grievance_id)
        result_two = self.service().process_grievance(second.grievance_id)

        self.assertEqual(result_two["status"], "ASSOCIATED")
        self.assertEqual(result_one["incident_id"], result_two["incident_id"])

    def test_non_transitive_resemblance_does_not_auto_group_third_report(self):
        first = self.grievance(1, "case a")
        second = self.grievance(2, "case b")
        third = self.grievance(3, "case c")

        def angled_vectors(texts):
            angles = {
                "case a": 0.0,
                "case b": math.radians(35),
                "case c": math.radians(70),
            }
            return np.asarray([
                [math.cos(angles[text]), math.sin(angles[text])] + [0.0] * 766
                for text in texts
            ], dtype=np.float32)

        service = Agent4Service(self.db, embedding_encoder=angled_vectors)
        one = service.process_grievance(first.grievance_id)
        two = service.process_grievance(second.grievance_id)
        three = service.process_grievance(third.grievance_id)

        self.assertEqual(two["incident_id"], one["incident_id"])
        self.assertNotEqual(three["incident_id"], one["incident_id"])
        self.assertEqual(three["status"], "NO_MATCH")

    def test_old_reports_and_category_mismatch_create_separate_incidents(self):
        first = self.grievance(1, "Drain blocked at Market Road")
        old_report = self.grievance(
            2,
            "Drain blocked at Market Road",
            created_at=datetime.utcnow() + timedelta(days=40),
        )
        different_category = self.grievance(
            3,
            "Water supply is stopped at Market Road",
            category_id="WATER",
            category="Water Supply",
            subcategory="Outage",
        )
        service = self.service()

        first_result = service.process_grievance(first.grievance_id)
        old_result = service.process_grievance(old_report.grievance_id)
        category_result = service.process_grievance(different_category.grievance_id)

        self.assertNotEqual(first_result["incident_id"], old_result["incident_id"])
        self.assertNotEqual(first_result["incident_id"], category_result["incident_id"])
        self.assertEqual(self.db.query(Grievance).count(), 3)

    def test_resolved_incident_recurrence_is_reviewed_not_reopened(self):
        first = self.grievance(1, "Drain blocked at Market Road")
        service = self.service()
        first_result = service.process_grievance(first.grievance_id)
        service.update_incident_status(
            first_result["incident_id"],
            "RESOLVED",
            "officer-1",
            "Drain cleared and inspected",
        )
        second = self.grievance(
            2,
            "Drain blocked again at Market Road",
            created_at=datetime.utcnow() + timedelta(days=1),
        )

        result = service.process_grievance(second.grievance_id)

        self.assertEqual(result["status"], "REVIEW_REQUIRED")
        self.assertNotEqual(first_result["incident_id"], result["incident_id"])
        original_incident = (
            self.db.query(Incident)
            .filter_by(incident_id=first_result["incident_id"])
            .first()
        )
        self.assertEqual(original_incident.incident_status, "RESOLVED")

    def test_sensitive_grievance_is_not_embedded_or_exposed_in_incident_review(self):
        grievance = self.grievance(1, "Private drainage complaint with identifying detail")
        self.db.add(
            AgentDecision(
                grievance_id=grievance.grievance_id,
                policy_version="V4",
                category_id="DRAIN",
                decision="HUMAN_REVIEW_REQUIRED",
                human_review_required=True,
                automated_processing_eligible=False,
                readiness_score=40,
                required_fields_complete=True,
                field_validation_passed=True,
                unresolved_ambiguity=False,
                sensitive=True,
                identity_hiding=False,
            )
        )
        self.db.commit()
        service = Agent4Service(
            self.db,
            embedding_encoder=lambda _texts: (_ for _ in ()).throw(
                AssertionError("restricted complaint must not be embedded")
            ),
        )

        result = service.process_grievance(grievance.grievance_id)
        details = service.get_incident_details(result["incident_id"])

        self.assertEqual(result["status"], "REVIEW_REQUIRED")
        self.assertIsNone(details["grievances"][0]["original_complaint"])
        self.assertTrue(details["grievances"][0]["privacy_restricted"])

    def test_incident_status_creates_independent_history_and_notifications(self):
        grievances = [
            self.grievance(1, "Drain blocked at Market Road"),
            self.grievance(2, "नाली जाम है Market Road पर"),
        ]
        service = self.service()
        results = [service.process_grievance(g.grievance_id) for g in grievances]
        self.assertEqual(results[0]["incident_id"], results[1]["incident_id"])

        service.update_incident_status(results[0]["incident_id"], "IN_PROGRESS", "officer-1")
        self.db.commit()
        service.process_pending_propagations()
        service.process_pending_notifications()
        self.db.expire_all()

        for grievance in grievances:
            current = self.db.get(Grievance, grievance.id)
            self.assertEqual(current.status, "Submitted")
            propagated = [
                item
                for item in current.status_history_json
                if item.get("source") == "incident_propagation"
            ]
            self.assertEqual(len(propagated), 1)
            self.assertEqual(propagated[0]["incident_status"], "IN_PROGRESS")
        self.assertEqual(self.db.query(NotificationOutbox).count(), 4)
        self.assertEqual(self.db.query(NotificationInbox).count(), 4)

    def test_one_propagation_failure_does_not_block_other_grievances_and_is_retryable(self):
        grievances = [
            self.grievance(1, "Drain blocked at Market Road"),
            self.grievance(2, "नाली जाम है Market Road पर"),
        ]
        service = self.service()
        results = [service.process_grievance(g.grievance_id) for g in grievances]
        original_add_outbox = service._add_outbox

        def fail_one(grievance, incident, key, event_type, payload):
            if key.startswith("incident-status:") and grievance.grievance_id == grievances[0].grievance_id:
                raise RuntimeError("simulated per-grievance propagation failure")
            return original_add_outbox(grievance, incident, key, event_type, payload)

        service._add_outbox = fail_one
        update = service.update_incident_status(
            results[0]["incident_id"],
            "IN_PROGRESS",
            "officer-1",
        )
        self.assertEqual(update["propagation"]["processed"], 1)
        self.assertEqual(update["propagation"]["failed"], 1)
        service._add_outbox = original_add_outbox
        pending = (
            self.db.query(IncidentStatusPropagation)
            .filter_by(status="PENDING")
            .first()
        )
        self.assertIsNotNone(pending)
        pending.next_attempt_at = datetime.utcnow()
        self.db.commit()
        service.process_pending_propagations()

        for grievance in grievances:
            current = self.db.get(Grievance, grievance.id)
            self.assertEqual(
                sum(
                    item.get("source") == "incident_propagation"
                    for item in current.status_history_json
                ),
                1,
            )

    def test_failed_notification_remains_retryable_without_dropping_other_events(self):
        grievances = [
            self.grievance(1, "Drain blocked at Market Road"),
            self.grievance(2, "नाली जाम है Market Road पर"),
        ]
        service = self.service()
        results = [service.process_grievance(g.grievance_id) for g in grievances]
        service.update_incident_status(results[0]["incident_id"], "IN_PROGRESS", "officer-1")
        self.db.commit()
        service.process_pending_propagations()
        self.db.query(NotificationInbox).delete()
        for event in self.db.query(NotificationOutbox).all():
            event.status = "PENDING"
            event.available_at = None
            event.next_attempt_at = datetime.utcnow()
        self.db.commit()

        publish = service._publish_notification

        def fail_first_citizen(row):
            if row.grievance_id == grievances[0].grievance_id:
                raise RuntimeError("delivery failed")
            publish(row)

        service._publish_notification = fail_first_citizen
        service.process_pending_notifications(limit=10)
        self.db.expire_all()

        events = self.db.query(NotificationOutbox).order_by(NotificationOutbox.id).all()
        self.assertEqual(len(events), 4)
        self.assertEqual(
            sum(event.status == "PENDING" and event.attempts == 1 for event in events),
            2,
        )
        self.assertEqual(sum(event.status == "AVAILABLE" for event in events), 2)

    def test_individual_status_notification_survives_without_incident_association(self):
        grievance = self.grievance(1, "Drain blocked at Market Road")
        grievance.status = "In Progress"
        event_id = str(uuid.uuid4())
        service = self.service()

        service.queue_grievance_status_notification(grievance.grievance_id, event_id)
        self.db.commit()
        service.process_pending_notifications()
        self.db.expire_all()

        outbox = (
            self.db.query(NotificationOutbox)
            .filter_by(idempotency_key=f"grievance-status:{event_id}")
            .one()
        )
        self.assertIsNone(outbox.incident_id)
        self.assertEqual(
            self.db.query(NotificationInbox).filter_by(outbox_id=outbox.id).count(),
            1,
        )
        tracking = service.get_grievance_incident(grievance.grievance_id)
        self.assertEqual(len(tracking["notifications"]), 1)
        self.assertEqual(
            tracking["notifications"][0]["event_type"],
            "GRIEVANCE_STATUS_UPDATED",
        )

    def test_haversine_distance(self):
        distance = haversine_distance_meters(18.5204, 73.8567, 19.0760, 72.8777)
        self.assertTrue(math.isclose(distance, 119_000, rel_tol=0.04))

    def test_incident_api_enforces_officer_and_citizen_ownership(self):
        grievance = self.grievance(1, "Drain blocked at Market Road")
        Agent4Service(self.db, embedding_encoder=self.encoder).process_grievance(
            grievance.grievance_id
        )
        application = FastAPI()
        application.include_router(grievance_router)
        application.include_router(agent4_router)

        def override_database():
            yield self.db

        application.dependency_overrides[get_db] = override_database
        client = TestClient(application)
        citizen_token = create_token(self.citizen_ids[1], "citizen")
        officer_token = create_token(self.officer_id, "officer")

        forbidden = client.get(
            "/agent4/incidents",
            headers={"Authorization": f"Bearer {citizen_token}"},
        )
        own = client.get(
            f"/agent4/grievances/{grievance.grievance_id}/incident",
            headers={"Authorization": f"Bearer {citizen_token}"},
        )
        other = client.get(
            f"/agent4/grievances/{grievance.grievance_id}/incident",
            headers={
                "Authorization": f"Bearer {create_token(self.citizen_ids[2], 'citizen')}"
            },
        )
        officer = client.get(
            "/agent4/incidents",
            headers={"Authorization": f"Bearer {officer_token}"},
        )
        citizen_summary = client.get(
            "/agent4/detections/summary",
            headers={"Authorization": f"Bearer {citizen_token}"},
        )
        officer_summary = client.get(
            "/agent4/detections/summary",
            headers={"Authorization": f"Bearer {officer_token}"},
        )
        status_update = client.patch(
            f"/grievances/{grievance.grievance_id}/status",
            headers={"Authorization": f"Bearer {officer_token}"},
            json={"status": "In Progress"},
        )
        notifications = client.get(
            f"/agent4/notifications/my?grievance_id={grievance.grievance_id}",
            headers={"Authorization": f"Bearer {citizen_token}"},
        )

        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(other.status_code, 404)
        self.assertEqual(officer.status_code, 200)
        self.assertEqual(citizen_summary.status_code, 403)
        self.assertEqual(officer_summary.status_code, 200)
        self.assertIn("unprocessed_grievances", officer_summary.json())
        self.assertEqual(status_update.status_code, 200)
        self.assertTrue(
            any(
                event["event_type"] == "GRIEVANCE_STATUS_UPDATED"
                and event["delivery_status"] == "AVAILABLE_IN_APP_NOT_CONFIRMED_READ"
                for event in notifications.json()
            )
        )

    def test_repeated_processing_is_idempotent(self):
        grievance = self.grievance(1, "Drain blocked at Market Road")
        service = self.service()

        first = service.process_grievance(grievance.grievance_id)
        second = service.process_grievance(grievance.grievance_id)

        self.assertEqual(first["incident_id"], second["incident_id"])
        self.assertEqual(self.db.query(Incident).count(), 1)
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter_by(grievance_id=grievance.grievance_id, active=True)
            .count(),
            1,
        )

    def test_backfill_groups_preexisting_grievances_and_reports_remaining_work(self):
        self.grievance(1, "Drain blocked at Market Road")
        second = self.grievance(2, "Drain clogged at Market Road")
        service = self.service()

        self.assertEqual(service.detection_summary()["unprocessed_grievances"], 2)
        result = service.backfill_unprocessed_grievances(limit=1)

        self.assertEqual(result["considered"], 1)
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(service.detection_summary()["unprocessed_grievances"], 1)

        second_result = service.backfill_unprocessed_grievances(limit=1)

        self.assertEqual(second_result["remaining"], 0)
        self.assertEqual(second_result["completed"], 1)
        self.assertEqual(
            service.detection_summary()["multi_grievance_incidents"],
            1,
        )
        self.assertEqual(
            self.db.query(IncidentGrievance)
            .filter(IncidentGrievance.active.is_(True))
            .count(),
            2,
        )

    def test_concurrent_reports_serialize_and_create_one_shared_incident(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = os.path.join(temp_dir, "agent4_concurrency.db")
            engine = create_engine(
                URL.create("sqlite", database=database_path),
                connect_args={"check_same_thread": False, "timeout": 10},
            )
            Base.metadata.create_all(engine)
            factory = sessionmaker(bind=engine, expire_on_commit=False)
            setup = factory()
            setup.add_all([
                Citizen(id="concurrent-1", name="One", email="one@example.test", password_hash="x"),
                Citizen(id="concurrent-2", name="Two", email="two@example.test", password_hash="x"),
            ])
            first = Grievance(
                grievance_id="GRV-2026-91001",
                citizen_id="concurrent-1",
                original_complaint="Drain blocked at Market Road",
                category_id="DRAIN",
                category="Drainage",
                subcategory="Blockage",
                location="Market Road",
                department="Public Works",
                structured_json={"extracted":{"location_details":{"area":"Market Road","street":"Market Road"}}},
                status_history_json=[],
            )
            second = Grievance(
                grievance_id="GRV-2026-91002",
                citizen_id="concurrent-2",
                original_complaint="नाली जाम है Market Road पर",
                category_id="DRAIN",
                category="Drainage",
                subcategory="Blockage",
                location="Market Road",
                department="Public Works",
                structured_json={"extracted":{"location_details":{"area":"Market Road","street":"Market Road"}}},
                status_history_json=[],
            )
            setup.add_all([first, second])
            setup.commit()
            setup.close()
            barrier = threading.Barrier(2)
            results = []
            errors = []

            def detect(grievance_id):
                session = factory()
                try:
                    barrier.wait()
                    result = Agent4Service(
                        session,
                        embedding_encoder=Agent4LifecycleTests.encode_by_issue,
                    ).process_grievance(grievance_id)
                    results.append(result)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    session.close()

            threads = [
                threading.Thread(target=detect, args=(first.grievance_id,)),
                threading.Thread(target=detect, args=(second.grievance_id,)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

            verify = factory()
            self.assertFalse(errors)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(len(results), 2)
            self.assertTrue(
                all(result["status"] in {"NO_MATCH", "ASSOCIATED"} for result in results)
            )
            self.assertEqual(verify.query(Incident).count(), 1)
            self.assertEqual(
                verify.query(IncidentGrievance)
                .filter(IncidentGrievance.active.is_(True))
                .count(),
                2,
            )
            verify.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
