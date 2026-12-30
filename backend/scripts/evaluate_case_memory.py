from pathlib import Path
import csv
import numpy as np
from sentence_transformers import SentenceTransformer

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATASET = PROJECT_ROOT / "datasets" / "V1" / "mock_grievance_history.csv"

MODEL_NAME = "intfloat/multilingual-e5-base"
TOP_K = 5

TESTS = [
    {
        "category": "Water Supply",
        "queries": [
            ("English", "query: Water supply has been irregular for several days."),
            ("Hindi", "query: पिछले कई दिनों से पानी की आपूर्ति नियमित नहीं है।"),
            ("Marathi", "query: गेल्या काही दिवसांपासून पाणीपुरवठा अनियमित आहे.")
        ]
    },
    {
        "category": "Sanitation and Waste",
        "queries": [
            ("English", "query: Garbage is accumulating in the public area."),
            ("Hindi", "query: सार्वजनिक जगह पर कचरा जमा हो रहा है।"),
            ("Marathi", "query: सार्वजनिक ठिकाणी कचरा साचत आहे.")
        ]
    },
    {
        "category": "Drainage and Flooding",
        "queries": [
            ("English", "query: The roadside drain is blocked and water is stagnating."),
            ("Hindi", "query: सड़क किनारे नाली बंद है और पानी जमा हो रहा है।"),
            ("Marathi", "query: रस्त्याच्या कडेला असलेली गटार तुंबली आहे आणि पाणी साचले आहे.")
        ]
    },
    {
        "category": "Roads and Infrastructure",
        "queries": [
            ("English", "query: The footpath is broken and difficult for pedestrians."),
            ("Hindi", "query: फुटपाथ टूटा हुआ है और पैदल चलना मुश्किल है।"),
            ("Marathi", "query: पदपथ तुटलेला आहे आणि पादचाऱ्यांना चालणे कठीण आहे.")
        ]
    },
    {
        "category": "Street Lighting and Electricity",
        "queries": [
            ("English", "query: Streetlights on the lane are not working."),
            ("Hindi", "query: गली की स्ट्रीट लाइटें बंद हैं।"),
            ("Marathi", "query: गल्लीतील पथदिवे बंद आहेत.")
        ]
    },
    {
        "category": "Animal Husbandry",
        "queries": [
            ("English", "query: The scheduled veterinary visit did not happen."),
            ("Hindi", "query: निर्धारित पशु चिकित्सा दौरा नहीं हुआ।"),
            ("Marathi", "query: नियोजित पशुवैद्यकीय भेट झाली नाही.")
        ]
    }
]


def main():
    if not DATASET.exists():
        raise FileNotFoundError(f"Dataset not found: {DATASET}")

    with DATASET.open("r", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))

    safe_rows = [
        row for row in rows
        if row.get("sensitive", "").strip().lower() == "false"
        and row.get("identity_hiding", "").strip().lower() == "false"
    ]

    print("Total dataset records:", len(rows))
    print("Eligible non-sensitive records:", len(safe_rows))

    if not safe_rows:
        raise RuntimeError("No eligible historical cases available.")

    categories = {row["category"].strip() for row in safe_rows}

    for test in TESTS:
        if test["category"] not in categories:
            raise ValueError(
                f"Expected category not found in dataset: {test['category']}"
            )

    model = SentenceTransformer(MODEL_NAME, device="cpu")

    passages = [
        "passage: " + row["complaint_text"].strip()
        for row in safe_rows
    ]

    print("\nGenerating historical case embeddings...")
    passage_vectors = model.encode(
        passages,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=True
    )

    results = []

    print("\n========== CATEGORY RETRIEVAL EVALUATION ==========")

    for test in TESTS:
        expected_category = test["category"]

        for language, query in test["queries"]:
            query_vector = model.encode(
                [query],
                normalize_embeddings=True,
                convert_to_numpy=True
            )[0]

            scores = passage_vectors @ query_vector
            top_indices = np.argsort(scores)[::-1][:TOP_K]

            retrieved_categories = [
                safe_rows[index]["category"].strip()
                for index in top_indices
            ]

            first_match_rank = next(
                (
                    rank
                    for rank, category in enumerate(
                        retrieved_categories, start=1
                    )
                    if category == expected_category
                ),
                None
            )

            hit1 = int(
                bool(retrieved_categories)
                and retrieved_categories[0] == expected_category
            )
            hit3 = int(expected_category in retrieved_categories[:3])
            hit5 = int(expected_category in retrieved_categories[:5])
            reciprocal_rank = (
                1 / first_match_rank if first_match_rank else 0
            )

            results.append({
                "category": expected_category,
                "language": language,
                "hit1": hit1,
                "hit3": hit3,
                "hit5": hit5,
                "rr": reciprocal_rank
            })

            print("\n" + "-" * 65)
            print("Expected category:", expected_category)
            print("Language:", language)
            print("Query:", query)
            print("First matching category rank:", first_match_rank or ">5")

            for rank, index in enumerate(top_indices, start=1):
                row = safe_rows[index]
                print(
                    f"{rank}. {row['grievance_id']} | "
                    f"{row['category']} | "
                    f"score={scores[index]:.4f} | "
                    f"status={row['status']}"
                )
                print("   ", row["complaint_text"])

    total = len(results)

    print("\n\n========== CATEGORY RETRIEVAL RESULTS ==========")
    print("Total test queries:", total)
    print(f"Category Hit@1: {sum(r['hit1'] for r in results) / total:.4f}")
    print(f"Category Hit@3: {sum(r['hit3'] for r in results) / total:.4f}")
    print(f"Category Hit@5: {sum(r['hit5'] for r in results) / total:.4f}")
    print(f"Mean Reciprocal Rank: {sum(r['rr'] for r in results) / total:.4f}")

    print("\n========== LANGUAGE-WISE RESULTS ==========")

    for language in ("English", "Hindi", "Marathi"):
        subset = [r for r in results if r["language"] == language]
        count = len(subset)

        print(f"\n{language} ({count} queries)")
        print(f"Hit@1: {sum(r['hit1'] for r in subset) / count:.4f}")
        print(f"Hit@3: {sum(r['hit3'] for r in subset) / count:.4f}")
        print(f"Hit@5: {sum(r['hit5'] for r in subset) / count:.4f}")
        print(f"MRR: {sum(r['rr'] for r in subset) / count:.4f}")

    print("\nEvaluation completed.")
    print("Database records were not modified.")
    print("Note: These are category-level retrieval metrics,")
    print("not proof that every retrieved case is individually relevant.")


if __name__ == "__main__":
    main()
