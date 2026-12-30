from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

import numpy as np
from sentence_transformers import SentenceTransformer
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from app.agents.intake.agent import ConversationalIntakeAgent

LOGGER = logging.getLogger(__name__)

MODEL_NAME = "intfloat/multilingual-e5-base"
EMBEDDING_VERSION = "e5-base-v1"
EXPECTED_DIMENSION = 768

_model = None
_model_lock = threading.Lock()
_case_memory_engine = None
_case_memory_session_factory = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                _model = SentenceTransformer(MODEL_NAME, device="cpu")
    return _model


def encode_query_embeddings(complaints: list[str]) -> np.ndarray:
    """Encode pairwise incident-comparison texts using the shared E5 model."""
    if not complaints or any(not isinstance(item, str) or not item.strip() for item in complaints):
        raise ValueError("At least one non-empty complaint is required.")
    vectors = np.asarray(
        _get_model().encode(
            ["query: " + complaint.strip() for complaint in complaints],
            normalize_embeddings=True,
            convert_to_numpy=True,
        ),
        dtype=np.float32,
    )
    if vectors.shape != (len(complaints), EXPECTED_DIMENSION):
        raise ValueError(
            f"Expected {len(complaints)} embeddings with {EXPECTED_DIMENSION} dimensions."
        )
    if not np.isfinite(vectors).all():
        raise ValueError("Embedding output contains non-finite values.")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.allclose(norms, 1.0, atol=1e-3):
        raise ValueError("Embedding output is not normalized.")
    return vectors


def _get_case_memory_session() -> Session | None:
    global _case_memory_engine, _case_memory_session_factory
    url = os.getenv("CASE_MEMORY_DATABASE_URL", "").strip()
    if not url:
        return None
    if _case_memory_engine is None:
        _case_memory_engine = create_engine(url, pool_pre_ping=True)
        _case_memory_session_factory = sessionmaker(
            bind=_case_memory_engine,
            autoflush=False,
            autocommit=False,
        )
    return _case_memory_session_factory()


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


class CaseMemoryService:
    """Privacy-filtered historical case retrieval. Evidence only; never makes decisions."""

    def __init__(self, db: Session | None):
        separate_db = _get_case_memory_session()
        self.db = separate_db or db
        self._owns_db = separate_db is not None

    def retrieve(self, complaint: str, top_k: int = 5) -> dict:
        complaint = (complaint or "").strip()
        if not complaint:
            return {
                "status": "invalid_query",
                "evidence": [],
                "message": "A non-empty complaint is required.",
                "model": MODEL_NAME,
                "embedding_version": EMBEDDING_VERSION,
            }

        top_k = max(1, min(int(top_k), 10))

        try:
            if self.db is None:
                raise RuntimeError("Case-memory database session unavailable")
            model = _get_model()
            vector = model.encode(
                ["query: " + complaint],
                normalize_embeddings=True,
                convert_to_numpy=True,
            )[0]

            if len(vector) != EXPECTED_DIMENSION:
                raise ValueError(
                    f"Expected {EXPECTED_DIMENSION} dimensions; got {len(vector)}"
                )

            vector_literal = "[" + ",".join(
                f"{float(value):.8f}" for value in vector
            ) + "]"

            rows = self.db.execute(
                text("""
                    SELECT
                        c.case_id,
                        c.data,
                        c.search_text,
                        e.data_origin,
                        1 - (e.embedding <=> CAST(:query_vector AS vector))
                            AS similarity
                    FROM cm_case_embeddings_v2 e
                    JOIN cm_cases c ON c.case_id = e.case_id
                    WHERE e.embedding_version = :embedding_version
                      AND LOWER(COALESCE(c.data->>'sensitive', 'false')) <> 'true'
                      AND LOWER(COALESCE(c.data->>'identity_hiding', 'false')) <> 'true'
                    ORDER BY e.embedding <=> CAST(:query_vector AS vector)
                    LIMIT :top_k
                """),
                {
                    "query_vector": vector_literal,
                    "embedding_version": EMBEDDING_VERSION,
                    "top_k": top_k,
                },
            ).mappings().all()

            evidence = []
            category_lookup = ConversationalIntakeAgent("V4")

            for row in rows:
                data = _as_dict(row["data"])
                resolution = (data.get("resolution") or "").strip()
                status = data.get("status") or "Unknown"
                category_id = data.get("category_id")
                category = data.get("category")
                if not category and category_id:
                    try:
                        category = category_lookup.get_category(category_id)["category"]
                    except Exception:
                        category = category_id
                provenance = row["data_origin"] or "SYNTHETIC_DEMO"
                resolution = (data.get("resolution") or "").strip()
                status = (data.get("status") or "Unknown").strip()
                resolution_available = bool(resolution)
                if status.lower() in {"in progress", "submitted"}:
                    resolution_available = False
                    resolution = ""

                evidence.append({
                    "case_id": row["case_id"],
                    "complaint": data.get("text") or row["search_text"],
                    "category": category,
                    "status": status,
                    "resolution": resolution or None,
                    "resolution_available": resolution_available,
                    "submitted_date": data.get("submitted"),
                    "resolution_date": data.get("resolved"),
                    "similarity": round(float(row["similarity"]), 4),
                    "provenance": provenance,
                    "source_record_provenance": provenance,
                    "synthetic_demo": provenance == "SYNTHETIC_DEMO",
                    "evidence_only": True,
                    "rationale": (
                        "Retrieved because the historical complaint is semantically "
                        "similar. Similarity is not a probability. Status and resolution "
                        "are supporting context only."
                    ),
                })

            return {
                "status": "success" if evidence else "no_results",
                "query": complaint,
                "retrieved_count": len(evidence),
                "top_k": top_k,
                "model": MODEL_NAME,
                "embedding_version": EMBEDDING_VERSION,
                "evidence": evidence,
                "decision_authority": False,
                "similarity_is_probability": False,
                "message": (
                    "Historical cases are supporting evidence, not final decisions."
                    if evidence else
                    "No eligible historical cases were retrieved."
                ),
            }

        except Exception:
            LOGGER.exception("Case-memory retrieval failed")
            return {
                "status": "unavailable",
                "evidence": [],
                "model": MODEL_NAME,
                "embedding_version": EMBEDDING_VERSION,
                "decision_authority": False,
                "similarity_is_probability": False,
                "message": "Case memory is temporarily unavailable. Continue without historical evidence.",
            }
        finally:
            if self._owns_db and self.db is not None:
                self.db.close()
