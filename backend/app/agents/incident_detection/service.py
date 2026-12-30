from __future__ import annotations

import json
import logging
import math
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import numpy as np
from sqlalchemy import func, or_, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.agents.case_memory.service import (
    EMBEDDING_VERSION,
    EXPECTED_DIMENSION,
    MODEL_NAME,
    encode_query_embeddings,
)
from app.models.grievance import AgentDecision, Grievance
from app.models.incident import (
    Agent4Lock,
    Incident,
    IncidentAssociationHistory,
    IncidentDetection,
    IncidentGrievance,
    IncidentStatusPropagation,
    NotificationInbox,
    NotificationOutbox,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_WEIGHTS = {
    "semantic": 0.50,
    "geographic": 0.30,
    "temporal": 0.15,
    "category": 0.05,
}
DEFAULT_MAX_ATTEMPTS = 5
INCIDENT_TRANSITIONS = {
    "OPEN": {"INVESTIGATING", "IN_PROGRESS", "RESOLVED"},
    "INVESTIGATING": {"IN_PROGRESS", "RESOLVED"},
    "IN_PROGRESS": {"RESOLVED"},
    "RESOLVED": {"REOPENED", "CLOSED"},
    "CLOSED": {"REOPENED"},
    "REOPENED": {"INVESTIGATING", "IN_PROGRESS", "RESOLVED"},
}


def _weights() -> dict[str, float]:
    raw = os.getenv("AGENT4_CLUSTER_WEIGHTS")
    if not raw:
        return dict(DEFAULT_WEIGHTS)
    try:
        configured = json.loads(raw)
        if set(configured) != set(DEFAULT_WEIGHTS):
            raise ValueError
        values = {key: float(configured[key]) for key in DEFAULT_WEIGHTS}
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            "AGENT4_CLUSTER_WEIGHTS must define semantic, geographic, temporal and category weights."
        ) from exc
    if any(not math.isfinite(value) or value < 0 for value in values.values()):
        raise ValueError("AGENT4_CLUSTER_WEIGHTS values must be non-negative.")
    total = sum(values.values())
    if total <= 0:
        raise ValueError("At least one Agent 4 score weight must be positive.")
    return {key: value / total for key, value in values.items()}


def _thresholds() -> tuple[float, float]:
    try:
        high = float(os.getenv("AGENT4_HIGH_THRESHOLD", "0.78"))
        medium = float(os.getenv("AGENT4_MEDIUM_THRESHOLD", "0.55"))
    except ValueError as exc:
        raise ValueError("Agent 4 score thresholds must be numeric.") from exc
    if not 0 <= medium < high <= 1:
        raise ValueError("Agent 4 thresholds must satisfy 0 <= medium < high <= 1.")
    return high, medium


@dataclass(frozen=True)
class CaseProfile:
    complaint: str
    category_id: str | None
    category: str | None
    subcategory: str | None
    department: str | None
    location: str | None
    location_details: dict[str, str]
    latitude: float | None
    longitude: float | None
    created_at: datetime | None


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[^\w]+", " ", value, flags=re.UNICODE).strip()


def haversine_distance_meters(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    earth_radius_meters = 6_371_000
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = math.radians(latitude_b - latitude_a)
    delta_lon = math.radians(longitude_b - longitude_a)
    value = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return 2 * earth_radius_meters * math.asin(math.sqrt(min(1.0, value)))


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _coordinates(latitude: object, longitude: object) -> tuple[float | None, float | None]:
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(lat) or not math.isfinite(lon):
        return None, None
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None, None
    return lat, lon


def _profile_from_grievance(grievance: Grievance) -> CaseProfile:
    structured = grievance.structured_json or {}
    extracted = structured.get("extracted") or {}
    details = extracted.get("location_details") or {}
    if not isinstance(details, dict):
        details = {}

    latitude = next(
        (value for value in (
            extracted.get("latitude"),
            details.get("latitude"),
            structured.get("latitude"),
        ) if value is not None),
        None,
    )
    longitude = next(
        (value for value in (
            extracted.get("longitude"),
            details.get("longitude"),
            structured.get("longitude"),
        ) if value is not None),
        None,
    )
    latitude, longitude = _coordinates(latitude, longitude)

    return CaseProfile(
        complaint=grievance.original_complaint,
        category_id=grievance.category_id,
        category=grievance.category,
        subcategory=grievance.subcategory,
        department=grievance.department,
        location=grievance.location,
        location_details={
            str(key): str(value)
            for key, value in details.items()
            if value is not None and key not in {"latitude", "longitude"}
        },
        latitude=latitude,
        longitude=longitude,
        created_at=_utc(grievance.created_at),
    )


def _profile_from_incident(incident: Incident) -> CaseProfile:
    details = incident.location_json if isinstance(incident.location_json, dict) else {}
    return CaseProfile(
        complaint=incident.normalized_issue_description,
        category_id=incident.category_id,
        category=incident.category,
        subcategory=incident.subcategory,
        department=incident.department,
        location=incident.location,
        location_details={
            str(key): str(value)
            for key, value in details.items()
            if value is not None and key not in {"latitude", "longitude"}
        },
        latitude=incident.latitude,
        longitude=incident.longitude,
        created_at=_utc(incident.last_reported_at),
    )


def _category_settings(category_id: str | None, category: str | None) -> tuple[float, float]:
    name = normalize_text(category or category_id)
    if any(token in name for token in ("streetlight", "street light", "lamp", "lighting")):
        radius_meters, window_days = 80.0, 5.0
    elif any(token in name for token in ("drain", "sewer", "nali", "गटार", "नाली")):
        radius_meters, window_days = 250.0, 7.0
    elif any(token in name for token in ("water", "supply", "पाणी", "पानी")):
        radius_meters, window_days = 1500.0, 3.0
    elif any(token in name for token in ("emergency", "fire", "flood", "आपत्कालीन")):
        radius_meters, window_days = 1000.0, 1.0
    else:
        radius_meters, window_days = 300.0, 3.0

    for variable, default in (
        ("AGENT4_SPATIAL_RADII_M", radius_meters),
        ("AGENT4_TEMPORAL_WINDOWS_DAYS", window_days),
    ):
        raw = os.getenv(variable)
        if not raw:
            continue
        try:
            overrides = json.loads(raw)
            if not isinstance(overrides, dict):
                raise ValueError
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"{variable} must be a JSON object.") from exc
        keys = [category_id, category, name]
        override = next(
            (
                overrides[key]
                for key in keys
                if key is not None and key in overrides
            ),
            None,
        )
        if override is not None:
            try:
                configured = float(override)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{variable} values must be numeric.") from exc
            if not math.isfinite(configured) or configured <= 0:
                raise ValueError(f"{variable} values must be positive.")
            if variable == "AGENT4_SPATIAL_RADII_M":
                radius_meters = configured
            else:
                window_days = configured
    return radius_meters, window_days


def _category_score(first: CaseProfile, second: CaseProfile) -> tuple[float, bool, str]:
    if first.category_id and second.category_id:
        if first.category_id.casefold() != second.category_id.casefold():
            return 0.0, False, "The policy category identifiers differ."
        category_score = 1.0
    elif first.category and second.category:
        if normalize_text(first.category) != normalize_text(second.category):
            return 0.0, False, "The grievance categories differ."
        category_score = 0.8
    else:
        category_score = 0.5

    if first.subcategory and second.subcategory:
        subcategory_score = (
            1.0
            if normalize_text(first.subcategory) == normalize_text(second.subcategory)
            else 0.35
        )
    else:
        subcategory_score = 0.5
    if first.department and second.department:
        department_score = (
            1.0
            if normalize_text(first.department) == normalize_text(second.department)
            else 0.25
        )
    else:
        department_score = 0.5

    score = category_score * 0.6 + subcategory_score * 0.25 + department_score * 0.15
    reason = (
        "Category, subcategory and department are compatible."
        if score >= 0.75
        else "Category information is incomplete or only partly compatible."
    )
    return score, True, reason


def _field(details: dict[str, str], *keys: str) -> str:
    normalized = {normalize_text(key).replace(" ", "_"): value for key, value in details.items()}
    return next(
        (
            normalize_text(normalized[key])
            for key in keys
            if normalized.get(key)
        ),
        "",
    )


def _geographic_score(
    first: CaseProfile,
    second: CaseProfile,
    radius_meters: float,
) -> tuple[float, bool, bool, str]:
    if None not in (first.latitude, first.longitude, second.latitude, second.longitude):
        distance = haversine_distance_meters(
            first.latitude,
            first.longitude,
            second.latitude,
            second.longitude,
        )
        if distance > radius_meters:
            return 0.0, False, True, f"Coordinates are {distance:.0f} m apart, beyond the {radius_meters:.0f} m issue radius."
        score = max(0.0, 1.0 - distance / radius_meters)
        return score, True, True, f"Coordinates are {distance:.0f} m apart within the {radius_meters:.0f} m issue radius."

    a, b = first.location_details, second.location_details
    locality_a = _field(a, "locality", "area", "neighborhood", "neighbourhood", "village")
    locality_b = _field(b, "locality", "area", "neighborhood", "neighbourhood", "village")
    street_a = _field(a, "street", "road")
    street_b = _field(b, "street", "road")
    landmark_a = _field(a, "landmark")
    landmark_b = _field(b, "landmark")
    ward_a = _field(a, "ward")
    ward_b = _field(b, "ward")
    taluka_a = _field(a, "taluka", "tehsil")
    taluka_b = _field(b, "taluka", "tehsil")
    district_a = _field(a, "district")
    district_b = _field(b, "district")

    if locality_a and locality_b and locality_a != locality_b:
        return 0.0, False, False, "The reported localities differ."
    if street_a and street_b and street_a != street_b and not locality_a:
        return 0.0, False, False, "The reported streets differ and no common locality is available."
    if ward_a and ward_b and ward_a != ward_b and not locality_a:
        return 0.0, False, False, "The reported wards differ."

    if locality_a and locality_b:
        if street_a and street_b and street_a == street_b:
            return 0.95, True, True, "Locality and street match."
        if landmark_a and landmark_b and landmark_a == landmark_b:
            return 0.9, True, True, "Locality and landmark match."
        return 0.75, True, False, "Locality matches; street-level precision is unavailable."
    if street_a and street_b and street_a == street_b:
        return 0.85, True, True, "Street names match."
    if landmark_a and landmark_b and landmark_a == landmark_b:
        return 0.8, True, True, "Landmarks match."
    if ward_a and ward_b and ward_a == ward_b:
        return 0.65, True, False, "Ward matches, but more precise location data is missing."
    if taluka_a and taluka_b and taluka_a == taluka_b:
        return 0.4, True, False, "Taluka matches; this is not sufficient evidence of the same location."
    if district_a and district_b and district_a == district_b:
        return 0.2, True, False, "District matches only; this is not sufficient evidence of the same location."

    raw_a, raw_b = normalize_text(first.location), normalize_text(second.location)
    if raw_a and raw_b and raw_a == raw_b:
        return 0.55, True, False, "Free-text locations match, but their geographic precision is uncertain."
    return 0.0, False, False, "No sufficiently precise geographic match is available."


def _temporal_score(
    incoming: CaseProfile,
    incident: Incident,
    window_days: float,
) -> tuple[float, bool, bool, str]:
    incoming_at = _utc(incoming.created_at)
    last_reported = _utc(incident.last_reported_at)
    if incoming_at is None or last_reported is None:
        return 0.0, False, False, "A timestamp is missing."
    time_anchor = last_reported
    recurrence = False
    resolved_at = _utc(incident.resolved_at)
    if incident.incident_status in {"RESOLVED", "CLOSED"}:
        recurrence = True
        if resolved_at and incoming_at > resolved_at:
            time_anchor = resolved_at
    seconds = abs((incoming_at - time_anchor).total_seconds())
    window_seconds = window_days * 86400
    if seconds > window_seconds:
        return 0.0, False, recurrence, f"Reports are outside the {window_days:g}-day issue window."
    score = max(0.0, 1.0 - seconds / window_seconds)
    if recurrence:
        return score, True, True, "The incident is resolved or closed; a recurrence requires officer review."
    return score, True, False, f"Reports are within the {window_days:g}-day issue window."


def compare_factor_scores(
    first: CaseProfile,
    second: CaseProfile,
    semantic_score: float,
    incident: Incident,
) -> dict:
    radius, window_days = _category_settings(first.category_id, first.category)
    category, category_compatible, category_reason = _category_score(first, second)
    department_compatible = not (
        first.department
        and second.department
        and normalize_text(first.department) != normalize_text(second.department)
    )
    geographic, geographic_compatible, precise_location, geographic_reason = _geographic_score(
        first, second, radius
    )
    temporal, temporal_compatible, recurrence, temporal_reason = _temporal_score(
        first, incident, window_days
    )
    semantic = min(1.0, max(0.0, float(semantic_score)))
    weights = _weights()
    high_threshold, medium_threshold = _thresholds()
    score = sum(
        weights[name] * value
        for name, value in (
            ("semantic", semantic),
            ("geographic", geographic),
            ("temporal", temporal),
            ("category", category),
        )
    )
    high = (
        score >= high_threshold
        and semantic >= 0.72
        and geographic >= 0.75
        and temporal >= 0.5
        and category >= 0.75
        and department_compatible
        and precise_location
        and not recurrence
        and category_compatible
        and geographic_compatible
        and temporal_compatible
    )
    medium = (
        score >= medium_threshold
        and semantic >= 0.45
        and geographic >= 0.35
        and temporal_compatible
        and category_compatible
        and geographic_compatible
    )
    classification = "HIGH" if high else "MEDIUM" if medium else "LOW"
    reasons = [category_reason, geographic_reason, temporal_reason]
    if not department_compatible:
        reasons.append("Departments differ; automatic grouping is blocked and review is required.")
    if recurrence:
        reasons.append("Possible recurrence is never automatically reopened or grouped.")
    elif not precise_location:
        reasons.append("Missing precise location reduces grouping confidence.")
    reasons.append("The score is a configurable heuristic, not a calibrated probability.")
    return {
        "score": round(score, 4),
        "classification": classification,
        "semantic_score": round(semantic, 4),
        "geographic_score": round(geographic, 4),
        "temporal_score": round(temporal, 4),
        "category_compatibility_score": round(category, 4),
        "geographic_compatible": geographic_compatible,
        "temporal_compatible": temporal_compatible,
        "category_compatible": category_compatible,
        "department_compatible": department_compatible,
        "weights": weights,
        "radius_meters": radius,
        "temporal_window_days": window_days,
        "precise_location": precise_location,
        "recurrence_review_required": recurrence,
        "automatic_grouping_allowed": high,
        "reasons": reasons,
    }


class Agent4Service:
    def __init__(
        self,
        db: Session,
        embedding_encoder: Callable[[list[str]], np.ndarray] | None = None,
        notification_publisher: Callable[[NotificationOutbox], None] | None = None,
    ):
        self.db = db
        self.embedding_encoder = embedding_encoder or encode_query_embeddings
        self._notification_publisher = notification_publisher

    def _encode(self, texts: list[str]) -> np.ndarray:
        vectors = np.asarray(self.embedding_encoder(texts), dtype=np.float32)
        if vectors.shape != (len(texts), EXPECTED_DIMENSION):
            raise ValueError("Embedding model returned an incompatible dimension.")
        if not np.isfinite(vectors).all():
            raise ValueError("Embedding model returned non-finite values.")
        norms = np.linalg.norm(vectors, axis=1)
        if not np.allclose(norms, 1.0, atol=1e-3):
            raise ValueError("Embedding model returned non-normalized vectors.")
        return vectors

    @staticmethod
    def _embedding_is_compatible(incident: Incident) -> bool:
        vector = incident.embedding_json
        if (
            incident.embedding_model != MODEL_NAME
            or incident.embedding_version != EMBEDDING_VERSION
            or incident.embedding_dimension != EXPECTED_DIMENSION
            or not isinstance(vector, list)
            or len(vector) != EXPECTED_DIMENSION
        ):
            return False
        try:
            values = np.asarray(vector, dtype=np.float32)
            return bool(
                np.isfinite(values).all()
                and np.isclose(np.linalg.norm(values), 1.0, atol=1e-3)
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _store_embedding(incident: Incident, vector: np.ndarray) -> None:
        incident.embedding_json = [float(value) for value in vector]
        incident.embedding_model = MODEL_NAME
        incident.embedding_version = EMBEDDING_VERSION
        incident.embedding_dimension = EXPECTED_DIMENSION

    def _acquire_cluster_lock(self) -> None:
        dialect = self.db.get_bind().dialect.name
        if dialect == "postgresql":
            self.db.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": 731_904_170_4},
            )
        elif dialect == "sqlite":
            statement = sqlite_insert(Agent4Lock).values(id="cluster", revision=1)
            statement = statement.on_conflict_do_update(
                index_elements=[Agent4Lock.id],
                set_={"revision": Agent4Lock.revision + 1},
            )
            self.db.execute(statement)

    def _candidate_incidents(self, profile: CaseProfile) -> list[Incident]:
        _, max_days = _category_settings(profile.category_id, profile.category)
        configured_days = os.getenv("AGENT4_MAX_CANDIDATE_WINDOW_DAYS", "30")
        try:
            configured_max_days = float(configured_days)
        except ValueError as exc:
            raise ValueError("AGENT4_MAX_CANDIDATE_WINDOW_DAYS must be numeric.") from exc
        if not math.isfinite(configured_max_days) or configured_max_days <= 0:
            raise ValueError("AGENT4_MAX_CANDIDATE_WINDOW_DAYS must be positive.")
        max_days = max(max_days, configured_max_days)
        timestamp = profile.created_at or datetime.now(timezone.utc)
        cutoff = timestamp - timedelta(days=max_days)
        if self.db.get_bind().dialect.name == "sqlite":
            cutoff = cutoff.replace(tzinfo=None)
        query = self.db.query(Incident).filter(
            or_(
                Incident.last_reported_at >= cutoff,
                Incident.resolved_at >= cutoff,
            )
        )
        if profile.category_id:
            query = query.filter(
                or_(
                    Incident.category_id == profile.category_id,
                    Incident.category_id.is_(None),
                )
            )
        return query.order_by(Incident.last_reported_at.desc()).limit(500).with_for_update().all()

    def _compare_candidates(
        self,
        profile: CaseProfile,
        candidates: list[Incident],
        persist_embeddings: bool,
    ) -> list[dict]:
        compatible = []
        for incident in candidates:
            if not normalize_text(incident.normalized_issue_description):
                continue
            other = _profile_from_incident(incident)
            category, category_ok, _ = _category_score(profile, other)
            _, geo_ok, _, _ = _geographic_score(
                profile,
                other,
                _category_settings(profile.category_id, profile.category)[0],
            )
            _, temporal_ok, _, _ = _temporal_score(
                profile,
                incident,
                _category_settings(profile.category_id, profile.category)[1],
            )
            if category_ok and geo_ok and temporal_ok:
                compatible.append((incident, other, category))
        if not compatible:
            return []

        uncached = [
            (index, item[0])
            for index, item in enumerate(compatible)
            if not self._embedding_is_compatible(item[0])
        ]
        texts = [profile.complaint] + [
            incident.normalized_issue_description for _, incident in uncached
        ]
        vectors = self._encode(texts)
        incoming_vector = vectors[0]
        candidate_vectors: dict[int, np.ndarray] = {
            index: np.asarray(incident.embedding_json, dtype=np.float32)
            for index, (incident, _, _) in enumerate(compatible)
            if self._embedding_is_compatible(incident)
        }
        for offset, (index, incident) in enumerate(uncached, start=1):
            candidate_vectors[index] = vectors[offset]
            if persist_embeddings:
                self._store_embedding(incident, vectors[offset])

        results = []
        for index, (incident, other, _) in enumerate(compatible):
            similarity = float(np.dot(incoming_vector, candidate_vectors[index]))
            scores = compare_factor_scores(profile, other, similarity, incident)
            results.append({
                "incident": incident,
                "incident_id": incident.incident_id,
                "scores": scores,
                "reasons": scores["reasons"],
            })
        return sorted(
            results,
            key=lambda item: (item["scores"]["score"], item["incident"].last_reported_at),
            reverse=True,
        )

    @staticmethod
    def _candidate_view(result: dict) -> dict:
        return {
            "incident_id": result["incident_id"],
            "classification": result["scores"]["classification"],
            "score": result["scores"]["score"],
            "score_is_probability": False,
            "components": {
                key: result["scores"][key]
                for key in (
                    "semantic_score",
                    "geographic_score",
                    "temporal_score",
                    "category_compatibility_score",
                )
            },
            "reasons": result["reasons"],
        }

    def analyze(
        self,
        complaint: str,
        *,
        category_id: str | None = None,
        category: str | None = None,
        subcategory: str | None = None,
        department: str | None = None,
        location: str | None = None,
        location_details: dict | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        created_at: datetime | None = None,
    ) -> dict:
        if not isinstance(complaint, str) or not complaint.strip():
            return {
                "status": "INVALID_QUERY",
                "candidates": [],
                "message": "A non-empty complaint is required.",
            }
        latitude, longitude = _coordinates(latitude, longitude)
        profile = CaseProfile(
            complaint=complaint.strip(),
            category_id=category_id,
            category=category,
            subcategory=subcategory,
            department=department,
            location=location,
            location_details={
                str(key): str(value)
                for key, value in (location_details or {}).items()
                if value is not None and key not in {"latitude", "longitude"}
            },
            latitude=latitude,
            longitude=longitude,
            created_at=_utc(created_at or datetime.now(timezone.utc)),
        )
        try:
            if self.db.in_transaction():
                self.db.commit()
            candidates = self._candidate_incidents(profile)
            results = self._compare_candidates(profile, candidates, persist_embeddings=False)
            self.db.rollback()
            return {
                "status": "MATCHES_FOUND" if results else "NO_MATCH",
                "candidates": [self._candidate_view(item) for item in results[:5]],
                "message": "Scores are heuristic evidence, not calibrated probabilities.",
                "model": MODEL_NAME,
                "embedding_version": EMBEDDING_VERSION,
            }
        except Exception as exc:
            self.db.rollback()
            LOGGER.error("Agent 4 analysis unavailable (%s).", type(exc).__name__)
            return {
                "status": "DETECTION_UNAVAILABLE",
                "candidates": [],
                "message": "Incident analysis is temporarily unavailable. The grievance remains independent.",
            }

    def _store_detection_failure(self, grievance_id: str, error_type: str) -> dict:
        self.db.rollback()
        try:
            detection = (
                self.db.query(IncidentDetection)
                .filter(IncidentDetection.grievance_id == grievance_id)
                .first()
            )
            if detection is None:
                detection = IncidentDetection(
                    grievance_id=grievance_id,
                    status="DETECTION_UNAVAILABLE",
                    attempts=1,
                    max_attempts=DEFAULT_MAX_ATTEMPTS,
                    next_attempt_at=datetime.utcnow() + timedelta(minutes=1),
                    result_json={},
                    last_error=error_type,
                )
                self.db.add(detection)
            else:
                detection.status = "DETECTION_UNAVAILABLE"
                detection.attempts += 1
                detection.next_attempt_at = datetime.utcnow() + timedelta(
                    minutes=min(30, 2 ** detection.attempts)
                )
                detection.last_error = error_type
            self.db.commit()
        except Exception:
            self.db.rollback()
            LOGGER.error("Agent 4 detection failure state could not be persisted.")
        return {
            "status": "DETECTION_UNAVAILABLE",
            "incident_id": None,
            "review_required": True,
            "message": "Incident detection is unavailable. The original grievance is preserved and may be retried.",
        }

    @staticmethod
    def _new_incident_id() -> str:
        return f"INC-{datetime.utcnow():%Y}-{uuid.uuid4().hex[:8].upper()}"

    def _create_incident(
        self,
        grievance: Grievance,
        profile: CaseProfile,
        vector: np.ndarray | None,
        result: dict | None,
        privacy_restricted: bool = False,
    ) -> Incident:
        incident = Incident(
            incident_id=self._new_incident_id(),
            title=(
                "Restricted grievance report"
                if privacy_restricted
                else grievance.original_complaint[:255]
            ),
            normalized_issue_description=(
                ""
                if privacy_restricted
                else normalize_text(grievance.original_complaint)
            ),
            category_id=grievance.category_id,
            category=grievance.category,
            subcategory=grievance.subcategory,
            location=grievance.location,
            location_json=profile.location_details,
            latitude=profile.latitude,
            longitude=profile.longitude,
            department=grievance.department,
            incident_status="OPEN",
            confidence_score=result["scores"]["score"] if result else 0.0,
            clustering_method="MULTI_FACTOR_HEURISTIC" if result else "SINGLE_REPORT",
            embedding_json=[float(value) for value in vector] if vector is not None else None,
            embedding_model=MODEL_NAME if vector is not None else None,
            embedding_version=EMBEDDING_VERSION if vector is not None else None,
            embedding_dimension=EXPECTED_DIMENSION if vector is not None else None,
            metadata_json={
                "score_is_probability": False,
                "initial_report_id": grievance.grievance_id,
                "association_review_required": privacy_restricted or bool(
                    result and result["scores"]["classification"] == "MEDIUM"
                ),
            },
            created_at=grievance.created_at,
            updated_at=datetime.utcnow(),
            last_reported_at=grievance.created_at,
        )
        self.db.add(incident)
        self.db.flush()
        return incident

    def _add_outbox(
        self,
        grievance: Grievance,
        incident: Incident,
        idempotency_key: str,
        event_type: str,
        payload: dict,
    ) -> None:
        existing = (
            self.db.query(NotificationOutbox)
            .filter(NotificationOutbox.idempotency_key == idempotency_key)
            .first()
        )
        if existing is None:
            self.db.add(
                NotificationOutbox(
                    idempotency_key=idempotency_key,
                    citizen_id=grievance.citizen_id,
                    grievance_id=grievance.grievance_id,
                    incident_id=incident.id,
                    event_type=event_type,
                    payload_json=payload,
                    status="PENDING",
                    attempts=0,
                    max_attempts=DEFAULT_MAX_ATTEMPTS,
                    next_attempt_at=datetime.utcnow(),
                )
            )

    def queue_grievance_status_notification(
        self,
        grievance_id: str,
        event_id: str,
    ) -> None:
        grievance = (
            self.db.query(Grievance)
            .filter(Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is None:
            raise LookupError("Grievance not found.")
        existing = (
            self.db.query(NotificationOutbox)
            .filter(NotificationOutbox.idempotency_key == f"grievance-status:{event_id}")
            .first()
        )
        if existing:
            return
        association = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.grievance_id == grievance_id,
                IncidentGrievance.active.is_(True),
            )
            .first()
        )
        incident = self.db.get(Incident, association.incident_id) if association else None
        self.db.add(
            NotificationOutbox(
                idempotency_key=f"grievance-status:{event_id}",
                citizen_id=grievance.citizen_id,
                grievance_id=grievance_id,
                incident_id=incident.id if incident else None,
                event_type="GRIEVANCE_STATUS_UPDATED",
                payload_json={
                    "grievance_id": grievance_id,
                    "grievance_status": grievance.status,
                    "incident_id": incident.incident_id if incident else None,
                    "incident_status": incident.incident_status if incident else None,
                },
                status="PENDING",
                attempts=0,
                max_attempts=DEFAULT_MAX_ATTEMPTS,
                next_attempt_at=datetime.utcnow(),
            )
        )

    def process_grievance(self, grievance_id: str) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        grievance = (
            self.db.query(Grievance)
            .filter(Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is None:
            return {
                "status": "DETECTION_UNAVAILABLE",
                "incident_id": None,
                "review_required": True,
                "message": "The saved grievance could not be loaded for incident detection.",
            }
        active = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.grievance_id == grievance_id,
                IncidentGrievance.active.is_(True),
            )
            .first()
        )
        if active is not None:
            incident = self.db.get(Incident, active.incident_id)
            detection = (
                self.db.query(IncidentDetection)
                .filter(IncidentDetection.grievance_id == grievance_id)
                .first()
            )
            self.db.rollback()
            return {
                "status": detection.status if detection else "ASSOCIATED",
                "incident_id": incident.incident_id if incident else None,
                "review_required": bool(
                    detection and detection.status == "REVIEW_REQUIRED"
                ),
                "message": "This grievance already has an active incident association.",
            }
        profile = _profile_from_grievance(grievance)
        decision = (
            self.db.query(AgentDecision)
            .filter(AgentDecision.grievance_id == grievance_id)
            .first()
        )
        privacy_restricted = bool(
            decision and (decision.sensitive is True or decision.identity_hiding is True)
        )
        self.db.commit()

        if not privacy_restricted:
            try:
                self._encode([profile.complaint])
            except Exception as exc:
                LOGGER.error("Agent 4 embedding generation failed (%s).", type(exc).__name__)
                return self._store_detection_failure(grievance_id, type(exc).__name__)

        try:
            with self.db.begin():
                self._acquire_cluster_lock()
                grievance = (
                    self.db.query(Grievance)
                    .filter(Grievance.grievance_id == grievance_id)
                    .with_for_update()
                    .first()
                )
                if grievance is None:
                    raise LookupError("Saved grievance is unavailable.")
                existing = (
                    self.db.query(IncidentGrievance)
                    .filter(
                        IncidentGrievance.grievance_id == grievance_id,
                        IncidentGrievance.active.is_(True),
                    )
                    .first()
                )
                if existing is not None:
                    incident = self.db.get(Incident, existing.incident_id)
                    return {
                        "status": "ASSOCIATED",
                        "incident_id": incident.incident_id if incident else None,
                        "review_required": False,
                        "message": "This grievance already has an active incident association.",
                    }

                profile = _profile_from_grievance(grievance)
                decision = (
                    self.db.query(AgentDecision)
                    .filter(AgentDecision.grievance_id == grievance_id)
                    .first()
                )
                privacy_restricted = bool(
                    decision
                    and (decision.sensitive is True or decision.identity_hiding is True)
                )
                candidates = [] if privacy_restricted else self._candidate_incidents(profile)
                results = (
                    []
                    if privacy_restricted
                    else self._compare_candidates(profile, candidates, persist_embeddings=True)
                )
                best_high = next(
                    (
                        item
                        for item in results
                        if item["scores"]["automatic_grouping_allowed"]
                    ),
                    None,
                )
                best_medium = next(
                    (
                        item
                        for item in results
                        if item["scores"]["classification"] == "MEDIUM"
                    ),
                    None,
                )

                if best_high:
                    incident = best_high["incident"]
                    association_type = "RELATED_REPORT"
                    association_status = "ACTIVE"
                    evidence = best_high["scores"]
                    reason = "Automatically grouped after all hard compatibility safeguards passed."
                    detection_status = "ASSOCIATED"
                    review_required = False
                    last_reported = _utc(incident.last_reported_at)
                    grievance_time = _utc(grievance.created_at)
                    if grievance_time and (last_reported is None or grievance_time > last_reported):
                        incident.last_reported_at = grievance.created_at
                    incident.updated_at = datetime.utcnow()
                else:
                    incident = self._create_incident(
                        grievance,
                        profile,
                        None
                        if privacy_restricted
                        else self._encode([profile.complaint])[0],
                        best_medium,
                        privacy_restricted=privacy_restricted,
                    )
                    association_type = "ROOT_REPORT"
                    association_status = "ACTIVE"
                    evidence = best_medium["scores"] if best_medium else {}
                    reason = (
                        "A possible match was retained for officer review; this grievance remains independently assigned to its own incident."
                        if best_medium
                        else "No eligible existing incident met the multi-factor matching safeguards."
                    )
                    detection_status = (
                        "REVIEW_REQUIRED"
                        if best_medium or privacy_restricted
                        else "NO_MATCH"
                    )
                    review_required = bool(best_medium or privacy_restricted)
                    if privacy_restricted:
                        reason = "Privacy policy requires authorized human review; semantic clustering was not run."

                association = IncidentGrievance(
                    incident_id=incident.id,
                    grievance_id=grievance_id,
                    association_type=association_type,
                    association_status=association_status,
                    association_confidence=evidence.get("score") if evidence else 0.0,
                    association_reason=reason,
                    evidence_json=evidence,
                    associated_by_type="system",
                    active=True,
                )
                self.db.add(association)
                self.db.flush()
                self.db.add(
                    IncidentAssociationHistory(
                        incident_id=incident.id,
                        grievance_id=grievance_id,
                        association_id=association.id,
                        action="ROOT_REPORTED" if association_type == "ROOT_REPORT" else "AUTO_ASSOCIATED",
                        actor_type="system",
                        reason=reason,
                        evidence_json=evidence,
                    )
                )

                if best_medium and not best_high:
                    suggested = best_medium["incident"]
                    proposal = IncidentGrievance(
                        incident_id=suggested.id,
                        grievance_id=grievance_id,
                        association_type="RELATED_REPORT",
                        association_status="PENDING_REVIEW",
                        association_confidence=best_medium["scores"]["score"],
                        association_reason="Medium-confidence candidate; officer approval is required.",
                        evidence_json=best_medium["scores"],
                        associated_by_type="system",
                        active=False,
                    )
                    self.db.add(proposal)
                    self.db.flush()
                    self.db.add(
                        IncidentAssociationHistory(
                            incident_id=suggested.id,
                            grievance_id=grievance_id,
                            association_id=proposal.id,
                            action="PROPOSED",
                            actor_type="system",
                            reason=proposal.association_reason,
                            evidence_json=best_medium["scores"],
                        )
                    )

                self._add_outbox(
                    grievance,
                    incident,
                    f"association:{grievance_id}:{incident.incident_id}",
                    "INCIDENT_ASSOCIATED",
                    {
                        "grievance_id": grievance_id,
                        "incident_id": incident.incident_id,
                        "association_status": association_status,
                        "review_required": review_required,
                    },
                )
                detection = (
                    self.db.query(IncidentDetection)
                    .filter(IncidentDetection.grievance_id == grievance_id)
                    .first()
                )
                if detection is None:
                    detection = IncidentDetection(
                        grievance_id=grievance_id,
                        status=detection_status,
                        attempts=1,
                        max_attempts=DEFAULT_MAX_ATTEMPTS,
                        result_json={
                            "incident_id": incident.incident_id,
                            "review_required": review_required,
                            "candidate": self._candidate_view(best_medium or best_high)
                            if best_medium or best_high
                            else None,
                        },
                    )
                    self.db.add(detection)
                else:
                    detection.status = detection_status
                    detection.attempts += 1
                    detection.last_error = None
                    detection.next_attempt_at = None
                    detection.result_json = {
                        "incident_id": incident.incident_id,
                        "review_required": review_required,
                        "candidate": self._candidate_view(best_medium or best_high)
                        if best_medium or best_high
                        else None,
                    }
                self.db.flush()
                result = {
                    "status": detection_status,
                    "incident_id": incident.incident_id,
                    "review_required": review_required,
                    "message": reason,
                }
            self.process_pending_notifications(limit=100)
            return result
        except Exception as exc:
            self.db.rollback()
            LOGGER.error("Agent 4 clustering transaction failed (%s).", type(exc).__name__)
            return self._store_detection_failure(grievance_id, type(exc).__name__)

    def associate_grievance(
        self,
        incident_id: str,
        grievance_id: str,
        officer_id: str,
        reason: str,
    ) -> dict:
        reason = (reason or "").strip()
        if len(reason) < 5:
            raise ValueError("A review reason of at least five characters is required.")
        if self.db.in_transaction():
            self.db.commit()
        with self.db.begin():
            incident = (
                self.db.query(Incident)
                .filter(Incident.incident_id == incident_id)
                .with_for_update()
                .first()
            )
            grievance = (
                self.db.query(Grievance)
                .filter(Grievance.grievance_id == grievance_id)
                .with_for_update()
                .first()
            )
            if incident is None or grievance is None:
                raise LookupError("Incident or grievance not found.")
            if incident.incident_status in {"RESOLVED", "CLOSED"}:
                raise ValueError("Reopen the incident through its authorized status workflow before associating a new grievance.")
            pending = (
                self.db.query(IncidentGrievance)
                .filter(
                    IncidentGrievance.incident_id == incident.id,
                    IncidentGrievance.grievance_id == grievance_id,
                    IncidentGrievance.active.is_(False),
                    IncidentGrievance.association_status == "PENDING_REVIEW",
                )
                .order_by(IncidentGrievance.associated_at.desc())
                .first()
            )
            current = (
                self.db.query(IncidentGrievance)
                .filter(
                    IncidentGrievance.grievance_id == grievance_id,
                    IncidentGrievance.active.is_(True),
                )
                .with_for_update()
                .first()
            )
            if current and current.incident_id == incident.id:
                raise ValueError("The grievance is already linked to this incident.")
            now = datetime.utcnow()
            if current:
                current.active = False
                current.association_status = "MOVED"
                current.updated_at = now
                self.db.add(
                    IncidentAssociationHistory(
                        incident_id=current.incident_id,
                        grievance_id=grievance_id,
                        association_id=current.id,
                        action="MOVED",
                        actor_type="officer",
                        actor_id=officer_id,
                        reason=reason,
                    )
                )
                self.db.flush()
            if pending:
                pending.active = True
                pending.association_status = "ACTIVE"
                pending.associated_by_type = "officer"
                pending.associated_by_id = officer_id
                pending.association_reason = reason
                pending.associated_at = now
                pending.updated_at = now
                association = pending
            else:
                association = IncidentGrievance(
                    incident_id=incident.id,
                    grievance_id=grievance_id,
                    association_type="RELATED_REPORT",
                    association_status="ACTIVE",
                    association_confidence=None,
                    association_reason=reason,
                    evidence_json={},
                    associated_by_type="officer",
                    associated_by_id=officer_id,
                    active=True,
                )
                self.db.add(association)
                self.db.flush()
            self.db.add(
                IncidentAssociationHistory(
                    incident_id=incident.id,
                    grievance_id=grievance_id,
                    association_id=association.id,
                    action="APPROVED_OR_MOVED",
                    actor_type="officer",
                    actor_id=officer_id,
                    reason=reason,
                    evidence_json=association.evidence_json or {},
                )
            )
            incident.updated_at = now
            self._add_outbox(
                grievance,
                incident,
                f"officer-association:{association.id}",
                "INCIDENT_ASSOCIATION_CHANGED",
                {"grievance_id": grievance_id, "incident_id": incident.incident_id},
            )
            return {
                "status": "ASSOCIATED",
                "incident_id": incident.incident_id,
                "grievance_id": grievance_id,
            }

    def remove_association(
        self,
        incident_id: str,
        grievance_id: str,
        officer_id: str,
        reason: str,
    ) -> dict:
        reason = (reason or "").strip()
        if len(reason) < 5:
            raise ValueError("A review reason of at least five characters is required.")
        if self.db.in_transaction():
            self.db.commit()
        with self.db.begin():
            incident = (
                self.db.query(Incident)
                .filter(Incident.incident_id == incident_id)
                .with_for_update()
                .first()
            )
            grievance = (
                self.db.query(Grievance)
                .filter(Grievance.grievance_id == grievance_id)
                .first()
            )
            association = (
                self.db.query(IncidentGrievance)
                .filter(
                    IncidentGrievance.incident_id == (incident.id if incident else ""),
                    IncidentGrievance.grievance_id == grievance_id,
                    IncidentGrievance.association_status.in_(("ACTIVE", "PENDING_REVIEW")),
                )
                .order_by(IncidentGrievance.active.desc(), IncidentGrievance.associated_at.desc())
                .with_for_update()
                .first()
            )
            if incident is None or grievance is None or association is None:
                raise LookupError("An active or proposed association was not found.")
            was_active = association.active
            association.active = False
            association.association_status = "REMOVED" if was_active else "REJECTED"
            association.updated_at = datetime.utcnow()
            self.db.add(
                IncidentAssociationHistory(
                    incident_id=incident.id,
                    grievance_id=grievance_id,
                    association_id=association.id,
                    action="REMOVED" if was_active else "REJECTED",
                    actor_type="officer",
                    actor_id=officer_id,
                    reason=reason,
                    evidence_json=association.evidence_json or {},
                )
            )
            self._add_outbox(
                grievance,
                incident,
                f"officer-association-removed:{association.id}",
                "INCIDENT_ASSOCIATION_CHANGED",
                {
                    "grievance_id": grievance_id,
                    "incident_id": incident.incident_id,
                    "association_removed": was_active,
                },
            )
            return {
                "status": association.association_status,
                "incident_id": incident.incident_id,
                "grievance_id": grievance_id,
                "grievance_preserved": True,
            }

    def update_incident_status(
        self,
        incident_id: str,
        new_status: str,
        officer_id: str,
        resolution: str | None = None,
    ) -> dict:
        new_status = new_status.strip().upper()
        if new_status not in INCIDENT_TRANSITIONS:
            raise ValueError("Unsupported incident status.")
        if new_status == "RESOLVED" and not (resolution or "").strip():
            raise ValueError("A resolution note is required to resolve an incident.")
        if self.db.in_transaction():
            self.db.commit()
        event_id = str(uuid.uuid4())
        with self.db.begin():
            incident = (
                self.db.query(Incident)
                .filter(Incident.incident_id == incident_id)
                .with_for_update()
                .first()
            )
            if incident is None:
                raise LookupError("Incident not found.")
            old_status = incident.incident_status
            if new_status not in INCIDENT_TRANSITIONS.get(old_status, set()):
                raise ValueError(f"Incident cannot transition from {old_status} to {new_status}.")
            incident.incident_status = new_status
            incident.updated_at = datetime.utcnow()
            incident.incident_resolution = (resolution or "").strip() or incident.incident_resolution
            if new_status == "RESOLVED":
                incident.resolved_at = datetime.utcnow()
            elif new_status == "REOPENED":
                incident.resolved_at = None
            associations = (
                self.db.query(IncidentGrievance)
                .filter(
                    IncidentGrievance.incident_id == incident.id,
                    IncidentGrievance.active.is_(True),
                )
                .all()
            )
            for association in associations:
                propagation = IncidentStatusPropagation(
                    event_id=event_id,
                    incident_id=incident.id,
                    grievance_id=association.grievance_id,
                    incident_status=new_status,
                    actor_id=officer_id,
                    status="PENDING",
                    attempts=0,
                    max_attempts=DEFAULT_MAX_ATTEMPTS,
                    next_attempt_at=datetime.utcnow(),
                )
                self.db.add(propagation)
            count = len(associations)
        processed = self.process_pending_propagations(event_id=event_id)
        self.process_pending_notifications(limit=100)
        return {
            "incident_id": incident_id,
            "previous_status": old_status,
            "incident_status": new_status,
            "affected_grievances": count,
            "propagation": processed,
            "status_mapping": "Incident status is recorded in each grievance's history; individual grievance status is not changed automatically.",
        }

    def _process_one_propagation(self, propagation_id: str) -> bool:
        try:
            if self.db.in_transaction():
                self.db.commit()
            with self.db.begin():
                propagation = (
                    self.db.query(IncidentStatusPropagation)
                    .filter(IncidentStatusPropagation.id == propagation_id)
                    .with_for_update()
                    .first()
                )
                if propagation is None or propagation.status != "PENDING":
                    return propagation is not None and propagation.status == "PROCESSED"
                grievance = (
                    self.db.query(Grievance)
                    .filter(Grievance.grievance_id == propagation.grievance_id)
                    .with_for_update()
                    .first()
                )
                incident = self.db.get(Incident, propagation.incident_id)
                if grievance is None or incident is None:
                    raise LookupError("Propagation target is unavailable.")
                history = list(grievance.status_history_json or [])
                if not any(item.get("event_id") == propagation.id for item in history):
                    history.append({
                        "status": grievance.status,
                        "incident_status": propagation.incident_status,
                        "incident_id": incident.incident_id,
                        "event_id": propagation.id,
                        "timestamp": datetime.utcnow().isoformat(),
                        "source": "incident_propagation",
                        "officer_id": propagation.actor_id,
                    })
                    grievance.status_history_json = history
                self._add_outbox(
                    grievance,
                    incident,
                    f"incident-status:{propagation.id}",
                    "INCIDENT_STATUS_UPDATED",
                    {
                        "grievance_id": grievance.grievance_id,
                        "incident_id": incident.incident_id,
                        "incident_status": propagation.incident_status,
                        "grievance_status": grievance.status,
                    },
                )
                propagation.status = "PROCESSED"
                propagation.processed_at = datetime.utcnow()
                propagation.last_error = None
            return True
        except Exception:
            self.db.rollback()
            LOGGER.error("Agent 4 status propagation failed.")
            try:
                propagation = self.db.get(IncidentStatusPropagation, propagation_id)
                if propagation and propagation.status == "PENDING":
                    propagation.attempts += 1
                    propagation.last_error = "Propagation processing failed; retry scheduled."
                    propagation.status = (
                        "FAILED"
                        if propagation.attempts >= propagation.max_attempts
                        else "PENDING"
                    )
                    propagation.next_attempt_at = datetime.utcnow() + timedelta(
                        seconds=min(300, 2 ** propagation.attempts)
                    )
                    self.db.commit()
            except Exception:
                self.db.rollback()
                LOGGER.error("Agent 4 propagation retry state could not be persisted.")
            return False

    def process_pending_propagations(
        self,
        *,
        event_id: str | None = None,
        limit: int = 100,
        retry_failed: bool = False,
    ) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        if retry_failed:
            failed_rows = (
                self.db.query(IncidentStatusPropagation)
                .filter(IncidentStatusPropagation.status == "FAILED")
                .order_by(IncidentStatusPropagation.created_at.asc())
                .limit(limit)
                .all()
            )
            for row in failed_rows:
                row.status = "PENDING"
                row.attempts = 0
                row.next_attempt_at = datetime.utcnow()
                row.last_error = None
            self.db.commit()
        query = self.db.query(IncidentStatusPropagation).filter(
            IncidentStatusPropagation.status.in_(
                ("PENDING",)
            ),
            IncidentStatusPropagation.next_attempt_at <= datetime.utcnow(),
        )
        if event_id:
            query = query.filter(IncidentStatusPropagation.event_id == event_id)
        rows = query.order_by(IncidentStatusPropagation.created_at.asc()).limit(limit).all()
        ids = [row.id for row in rows]
        self.db.commit()
        processed = failed = 0
        for row_id in ids:
            if self._process_one_propagation(row_id):
                processed += 1
            else:
                failed += 1
        return {"processed": processed, "failed": failed, "considered": len(ids)}

    def _publish_notification(self, row: NotificationOutbox) -> None:
        payload = row.payload_json or {}
        incident_id = payload.get("incident_id")
        if row.event_type == "INCIDENT_STATUS_UPDATED":
            title = "Incident status updated"
            message = (
                f"Incident {incident_id} is now {payload.get('incident_status', 'updated')}. "
                f"Your grievance {row.grievance_id} remains {payload.get('grievance_status', 'in review')}."
            )
        elif row.event_type == "GRIEVANCE_STATUS_UPDATED":
            title = "Your grievance status changed"
            message = f"Your grievance {row.grievance_id} is now {payload.get('grievance_status', 'updated')}."
            if incident_id:
                message += f" Related incident status: {payload.get('incident_status', 'updated')}."
        elif row.event_type == "INCIDENT_ASSOCIATED":
            title = "Incident reference available"
            message = f"Your grievance {row.grievance_id} is tracked under incident {incident_id}."
        else:
            title = "Incident association updated"
            message = f"The incident association for grievance {row.grievance_id} was updated."
        self.db.add(
            NotificationInbox(
                outbox_id=row.id,
                citizen_id=row.citizen_id,
                grievance_id=row.grievance_id,
                incident_id=row.incident_id,
                title=title,
                message=message,
            )
        )

    def process_pending_notifications(self, limit: int = 100) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        rows = (
            self.db.query(NotificationOutbox)
            .filter(
                NotificationOutbox.status == "PENDING",
                NotificationOutbox.next_attempt_at <= datetime.utcnow(),
            )
            .order_by(NotificationOutbox.created_at.asc())
            .limit(limit)
            .all()
        )
        ids = [row.id for row in rows]
        self.db.commit()
        published = failed = 0
        for outbox_id in ids:
            try:
                if self.db.in_transaction():
                    self.db.commit()
                with self.db.begin():
                    row = (
                        self.db.query(NotificationOutbox)
                        .filter(NotificationOutbox.id == outbox_id)
                        .with_for_update()
                        .first()
                    )
                    if row is None or row.status != "PENDING":
                        continue
                    existing = (
                        self.db.query(NotificationInbox)
                        .filter(NotificationInbox.outbox_id == row.id)
                        .first()
                    )
                    if existing is None:
                        if self._notification_publisher:
                            self._notification_publisher(row)
                        else:
                            self._publish_notification(row)
                        self.db.flush()
                    row.status = "AVAILABLE"
                    row.available_at = datetime.utcnow()
                    row.last_error = None
                published += 1
            except Exception:
                self.db.rollback()
                LOGGER.error("Agent 4 in-app notification publishing failed.")
                try:
                    row = self.db.get(NotificationOutbox, outbox_id)
                    if row and row.status == "PENDING":
                        row.attempts += 1
                        row.last_error = "In-app notification publishing failed; retry scheduled."
                        if row.attempts >= row.max_attempts:
                            row.status = "FAILED"
                        else:
                            row.next_attempt_at = datetime.utcnow() + timedelta(
                                seconds=min(300, 2 ** row.attempts)
                            )
                        self.db.commit()
                except Exception:
                    self.db.rollback()
                    LOGGER.error("Agent 4 notification retry state could not be persisted.")
                failed += 1
        return {"published": published, "failed": failed, "considered": len(ids)}

    def retry_failed_notifications(self, limit: int = 100) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        rows = (
            self.db.query(NotificationOutbox)
            .filter(NotificationOutbox.status == "FAILED")
            .order_by(NotificationOutbox.created_at.asc())
            .limit(limit)
            .all()
        )
        for row in rows:
            row.status = "PENDING"
            row.attempts = 0
            row.next_attempt_at = datetime.utcnow()
            row.last_error = None
        self.db.commit()
        return self.process_pending_notifications(limit=limit)

    def retry_detections(self, limit: int = 100, manual: bool = False) -> dict:
        if self.db.in_transaction():
            self.db.commit()
        if manual:
            rows = (
                self.db.query(IncidentDetection)
                .filter(IncidentDetection.status == "DETECTION_UNAVAILABLE")
                .order_by(IncidentDetection.updated_at.asc())
                .limit(limit)
                .all()
            )
            for row in rows:
                row.attempts = 0
                row.next_attempt_at = datetime.utcnow()
            self.db.commit()
        rows = (
            self.db.query(IncidentDetection)
            .filter(
                IncidentDetection.status == "DETECTION_UNAVAILABLE",
                IncidentDetection.attempts < IncidentDetection.max_attempts,
                IncidentDetection.next_attempt_at <= datetime.utcnow(),
            )
            .order_by(IncidentDetection.updated_at.asc())
            .limit(limit)
            .all()
        )
        grievance_ids = [row.grievance_id for row in rows]
        self.db.commit()
        completed = failed = 0
        for grievance_id in grievance_ids:
            result = self.process_grievance(grievance_id)
            if result["status"] == "DETECTION_UNAVAILABLE":
                failed += 1
            else:
                completed += 1
        return {"completed": completed, "failed": failed, "considered": len(grievance_ids)}

    def associate_review_decision(
        self,
        incident_id: str,
        grievance_id: str,
        officer_id: str,
        reason: str,
        approve: bool,
    ) -> dict:
        if approve:
            return self.associate_grievance(incident_id, grievance_id, officer_id, reason)
        return self.remove_association(incident_id, grievance_id, officer_id, reason)

    def get_grievance_incident(self, grievance_id: str) -> dict | None:
        association = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.grievance_id == grievance_id,
                IncidentGrievance.active.is_(True),
            )
            .first()
        )
        detection = (
            self.db.query(IncidentDetection)
            .filter(IncidentDetection.grievance_id == grievance_id)
            .first()
        )
        notifications = (
            self.db.query(NotificationOutbox)
            .filter(NotificationOutbox.grievance_id == grievance_id)
            .order_by(NotificationOutbox.created_at.desc())
            .all()
        )
        if association is None:
            return {
                "detection_status": detection.status if detection else "DETECTION_PENDING",
                "incident": None,
                "association": None,
                "notifications": [
                    {
                        "event_type": item.event_type,
                        "status": item.status,
                        "available_at": item.available_at.isoformat() if item.available_at else None,
                        "last_error": item.last_error,
                        "created_at": item.created_at.isoformat(),
                    }
                    for item in notifications
                ],
                "review_required": bool(
                    detection and detection.status in {"DETECTION_UNAVAILABLE", "REVIEW_REQUIRED"}
                ),
                "message": (
                    detection.last_error
                    if detection and detection.last_error
                    else "Incident association is pending."
                ),
            }
        incident = self.db.get(Incident, association.incident_id)
        if incident is None:
            return None
        pending = (
            self.db.query(IncidentGrievance)
            .filter(
                IncidentGrievance.grievance_id == grievance_id,
                IncidentGrievance.association_status == "PENDING_REVIEW",
                IncidentGrievance.active.is_(False),
            )
            .all()
        )
        history = (
            self.db.query(IncidentAssociationHistory)
            .filter(IncidentAssociationHistory.grievance_id == grievance_id)
            .order_by(IncidentAssociationHistory.created_at.asc())
            .all()
        )
        return {
            "detection_status": detection.status if detection else "ASSOCIATED",
            "incident": {
                "incident_id": incident.incident_id,
                "status": incident.incident_status,
                "title": incident.title,
                "last_reported_at": incident.last_reported_at.isoformat(),
                "resolution": incident.incident_resolution,
            },
            "association": {
                "association_type": association.association_type,
                "confidence_score": association.association_confidence,
                "score_is_probability": False,
                "reason": association.association_reason,
                "evidence": association.evidence_json,
            },
            "pending_associations": [
                {
                    "incident_id": (
                        self.db.get(Incident, proposal.incident_id).incident_id
                        if self.db.get(Incident, proposal.incident_id)
                        else None
                    ),
                    "association_id": proposal.id,
                    "confidence_score": proposal.association_confidence,
                    "reason": proposal.association_reason,
                    "evidence": proposal.evidence_json,
                }
                for proposal in pending
            ],
            "association_history": [
                {
                    "action": item.action,
                    "actor_type": item.actor_type,
                    "reason": item.reason,
                    "created_at": item.created_at.isoformat(),
                }
                for item in history
            ],
            "notifications": [
                {
                    "event_type": item.event_type,
                    "status": item.status,
                    "available_at": item.available_at.isoformat() if item.available_at else None,
                    "last_error": item.last_error,
                    "created_at": item.created_at.isoformat(),
                }
                for item in notifications
            ],
            "review_required": bool(
                detection and detection.status == "REVIEW_REQUIRED"
            ),
            "message": "Incident status is separate from the individual grievance status.",
        }

    def get_incident_details(self, incident_id: str) -> dict | None:
        incident = (
            self.db.query(Incident)
            .filter(Incident.incident_id == incident_id)
            .first()
        )
        if incident is None:
            return None
        associations = (
            self.db.query(IncidentGrievance, Grievance)
            .join(Grievance, Grievance.grievance_id == IncidentGrievance.grievance_id)
            .filter(IncidentGrievance.incident_id == incident.id)
            .order_by(IncidentGrievance.associated_at.asc())
            .all()
        )
        grievance_ids = [grievance.grievance_id for _, grievance in associations]
        decisions = (
            self.db.query(AgentDecision)
            .filter(AgentDecision.grievance_id.in_(grievance_ids))
            .all()
            if grievance_ids
            else []
        )
        decision_by_grievance = {item.grievance_id: item for item in decisions}
        grievance_details = []
        for association, grievance in associations:
            decision = decision_by_grievance.get(grievance.grievance_id)
            privacy_restricted = bool(
                decision
                and (
                    decision.sensitive is True
                    or decision.identity_hiding is True
                )
            )
            grievance_details.append({
                "grievance_id": grievance.grievance_id,
                "original_complaint": None if privacy_restricted else grievance.original_complaint,
                "privacy_restricted": privacy_restricted,
                "category": grievance.category,
                "location": grievance.location,
                "status": grievance.status,
                "created_at": grievance.created_at.isoformat(),
                "association_type": association.association_type,
                "association_status": association.association_status,
                "active": association.active,
                "confidence_score": association.association_confidence,
                "score_is_probability": False,
                "association_reason": association.association_reason,
                "evidence": association.evidence_json,
                "status_history": grievance.status_history_json or [],
            })
        return {
            "incident_id": incident.incident_id,
            "title": incident.title,
            "normalized_issue_description": incident.normalized_issue_description,
            "category": incident.category,
            "category_id": incident.category_id,
            "subcategory": incident.subcategory,
            "location": incident.location,
            "location_details": incident.location_json,
            "latitude": incident.latitude,
            "longitude": incident.longitude,
            "department": incident.department,
            "status": incident.incident_status,
            "confidence_score": incident.confidence_score,
            "score_is_probability": False,
            "clustering_method": incident.clustering_method,
            "incident_resolution": incident.incident_resolution,
            "created_at": incident.created_at.isoformat(),
            "updated_at": incident.updated_at.isoformat(),
            "last_reported_at": incident.last_reported_at.isoformat(),
            "grievance_count": sum(1 for association, _ in associations if association.active),
            "grievances": grievance_details,
        }

    def _unprocessed_grievance_query(self):
        active_association = (
            self.db.query(IncidentGrievance.id)
            .filter(
                IncidentGrievance.grievance_id == Grievance.grievance_id,
                IncidentGrievance.active.is_(True),
            )
            .exists()
        )
        return (
            self.db.query(Grievance.grievance_id)
            .outerjoin(
                IncidentDetection,
                IncidentDetection.grievance_id == Grievance.grievance_id,
            )
            .filter(IncidentDetection.id.is_(None), ~active_association)
        )

    def detection_summary(self) -> dict:
        return {
            "unprocessed_grievances": self._unprocessed_grievance_query().count(),
            "detection_unavailable": (
                self.db.query(IncidentDetection)
                .filter(IncidentDetection.status == "DETECTION_UNAVAILABLE")
                .count()
            ),
            "review_required": (
                self.db.query(IncidentDetection)
                .filter(IncidentDetection.status == "REVIEW_REQUIRED")
                .count()
            ),
            "multi_grievance_incidents": (
                self.db.query(IncidentGrievance.incident_id)
                .filter(IncidentGrievance.active.is_(True))
                .group_by(IncidentGrievance.incident_id)
                .having(func.count(IncidentGrievance.id) > 1)
                .count()
            ),
            "pending_association_proposals": (
                self.db.query(IncidentGrievance)
                .filter(IncidentGrievance.association_status == "PENDING_REVIEW")
                .count()
            ),
        }

    def backfill_unprocessed_grievances(self, limit: int = 25) -> dict:
        if not 1 <= limit <= 50:
            raise ValueError("Backfill limit must be between 1 and 50.")
        if self.db.in_transaction():
            self.db.commit()
        grievance_ids = [
            row[0]
            for row in self._unprocessed_grievance_query()
            .order_by(Grievance.created_at.asc(), Grievance.grievance_id.asc())
            .limit(limit)
            .all()
        ]
        self.db.commit()
        results = []
        for grievance_id in grievance_ids:
            result = self.process_grievance(grievance_id)
            results.append(
                {
                    "grievance_id": grievance_id,
                    "status": result["status"],
                    "incident_id": result.get("incident_id"),
                }
            )
        return {
            "considered": len(results),
            "completed": sum(
                item["status"] != "DETECTION_UNAVAILABLE" for item in results
            ),
            "failed": sum(
                item["status"] == "DETECTION_UNAVAILABLE" for item in results
            ),
            "remaining": self._unprocessed_grievance_query().count(),
            "results": results,
        }

    def list_incidents(self, limit: int = 100, offset: int = 0) -> dict:
        query = self.db.query(Incident).order_by(Incident.last_reported_at.desc())
        total = query.count()
        rows = query.offset(offset).limit(limit).all()
        return {
            "items": [
                {
                    "incident_id": incident.incident_id,
                    "title": incident.title,
                    "category": incident.category,
                    "location": incident.location,
                    "status": incident.incident_status,
                    "last_reported_at": incident.last_reported_at.isoformat(),
                    "grievance_count": self.db.query(IncidentGrievance)
                    .filter(
                        IncidentGrievance.incident_id == incident.id,
                        IncidentGrievance.active.is_(True),
                    )
                    .count(),
                    "review_count": self.db.query(IncidentGrievance)
                    .filter(
                        IncidentGrievance.incident_id == incident.id,
                        IncidentGrievance.association_status == "PENDING_REVIEW",
                    )
                    .count(),
                }
                for incident in rows
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def list_citizen_notifications(
        self,
        citizen_id: str,
        grievance_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        query = self.db.query(NotificationOutbox).filter(
            NotificationOutbox.citizen_id == citizen_id
        )
        if grievance_id:
            query = query.filter(NotificationOutbox.grievance_id == grievance_id)
        rows = query.order_by(NotificationOutbox.created_at.desc()).limit(limit).all()
        return [
            {
                "id": row.id,
                "grievance_id": row.grievance_id,
                "incident_id": (
                    self.db.get(Incident, row.incident_id).incident_id
                    if row.incident_id and self.db.get(Incident, row.incident_id)
                    else None
                ),
                "event_type": row.event_type,
                "delivery_status": (
                    "AVAILABLE_IN_APP_NOT_CONFIRMED_READ"
                    if row.status == "AVAILABLE"
                    else row.status
                ),
                "attempts": row.attempts,
                "last_error": row.last_error,
                "created_at": row.created_at.isoformat(),
                "available_at": row.available_at.isoformat() if row.available_at else None,
                "message": (
                    self.db.query(NotificationInbox.message)
                    .filter(NotificationInbox.outbox_id == row.id)
                    .scalar()
                ),
            }
            for row in rows
        ]

