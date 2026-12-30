from __future__ import annotations

import csv
import sys
from pathlib import Path

import numpy as np
from sentence_transformers import SentenceTransformer
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.db.session import engine

DATASET = ROOT / "datasets" / "V1" / "mock_grievance_history.csv"
MODEL_NAME = "intfloat/multilingual-e5-base"
EMBEDDING_VERSION = "e5-base-v1"
DIMENSION = 768
BATCH_SIZE = 32


def is_true(value: str) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes"}


def main():
    if not DATASET.exists():
        raise FileNotFoundError(f"Dataset not found: {DATASET}")

    with DATASET.open("r", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))

    safe_rows = [
        row for row in rows
        if not is_true(row.get("sensitive", "false"))
        and not is_true(row.get("identity_hiding", "false"))
    ]

    print("Dataset records:", len(rows))
    print("Privacy-eligible records:", len(safe_rows))

    if not safe_rows:
        raise RuntimeError("No privacy-eligible records found.")

    model = SentenceTransformer(MODEL_NAME, device="cpu")

    passages = [
        "passage: " + " ".join(filter(None, [
            row.get("grievance_id", ""),
            row.get("complaint_text", ""),
            row.get("broad_location_locality", ""),
            row.get("broad_location_taluka", ""),
            row.get("category", ""),
        ]))
        for row in safe_rows
    ]

    embeddings = model.encode(
        passages,
        batch_size=BATCH_SIZE,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=True,
    )

    if embeddings.shape != (len(safe_rows), DIMENSION):
        raise ValueError(f"Unexpected embedding shape: {embeddings.shape}")

    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS cm_case_embeddings_v2 (
                case_id TEXT PRIMARY KEY,
                embedding VECTOR(768) NOT NULL,
                model_name TEXT NOT NULL,
                embedding_version TEXT NOT NULL,
                data_origin TEXT NOT NULL,
                indexed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """))

        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS cm_case_embeddings_v2_hnsw
            ON cm_case_embeddings_v2
            USING hnsw (embedding vector_cosine_ops)
        """))

        connection.execute(text("""
            CREATE INDEX IF NOT EXISTS cm_case_embeddings_v2_version
            ON cm_case_embeddings_v2 (embedding_version)
        """))

        upsert_sql = text("""
            INSERT INTO cm_case_embeddings_v2 (
                case_id, embedding, model_name, embedding_version, data_origin
            )
            VALUES (
                :case_id, CAST(:embedding AS vector),
                :model_name, :embedding_version, :data_origin
            )
            ON CONFLICT (case_id) DO UPDATE SET
                embedding = EXCLUDED.embedding,
                model_name = EXCLUDED.model_name,
                embedding_version = EXCLUDED.embedding_version,
                data_origin = EXCLUDED.data_origin,
                indexed_at = NOW()
        """)

        for start in range(0, len(safe_rows), BATCH_SIZE):
            batch = []
            for row, vector in zip(
                safe_rows[start:start + BATCH_SIZE],
                embeddings[start:start + BATCH_SIZE],
            ):
                batch.append({
                    "case_id": row["grievance_id"],
                    "embedding": "[" + ",".join(
                        f"{float(value):.8f}" for value in vector
                    ) + "]",
                    "model_name": MODEL_NAME,
                    "embedding_version": EMBEDDING_VERSION,
                    "data_origin": row.get("data_origin") or "SYNTHETIC_DEMO",
                })

            connection.execute(upsert_sql, batch)
            print(
                f"Indexed {min(start + BATCH_SIZE, len(safe_rows))}"
                f"/{len(safe_rows)}"
            )

    with engine.connect() as connection:
        result = connection.execute(text("""
            SELECT COUNT(*)
            FROM cm_case_embeddings_v2
            WHERE embedding_version = :version
        """), {"version": EMBEDDING_VERSION}).scalar_one()

    print("\nIndexing completed.")
    print("Version:", EMBEDDING_VERSION)
    print("Indexed records:", result)
    print("Original cm_cases embeddings were not modified.")


if __name__ == "__main__":
    main()
