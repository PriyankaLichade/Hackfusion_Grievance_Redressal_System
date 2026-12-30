# Agent 4: Incident Detection and Grievance Clustering

## Purpose and invariants

Agent 4 relates independently submitted grievances to a shared operational incident. It does not deduplicate, reject, replace, or delete grievance records. A grievance keeps its original `grievance_id`, citizen ownership, complaint, attachments, decision, individual status, and status history. At most one active incident association is enforced per grievance; removed, moved, rejected, and proposed associations remain in audit history.

Sensitive and identity-hiding grievances are preserved but are not semantically embedded or automatically clustered. They receive a separate incident and require authorized human review. Complaint text and citizen identity are not written to Agent 4 logs or notification payloads.

## Data model and migration

New tables:

- `incidents`: a root operational issue, its issue/location data, current incident status, and a model/version/dimension-checked root embedding.
- `incident_grievances`: active root/related reports and inactive association proposals/history.
- `incident_association_history`: append-only system/officer actions and reasons.
- `incident_detections`: explicit detection state and retry metadata for each saved grievance.
- `incident_status_propagations`: durable, independently retryable work item per affected grievance and incident-status event.
- `notification_outbox` and `notification_inbox`: idempotent per-citizen event creation and in-app availability.
- `agent4_locks`: SQLite serialization row; PostgreSQL uses a transaction-scoped advisory lock.

The PostgreSQL migration is idempotent and additive:

```powershell
psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f backend/migrations/20261231_agent4_incidents.sql
```

The application also creates the new SQLAlchemy tables during startup. The migration does not alter existing grievance rows or Agent 3's `cm_cases` / `cm_case_embeddings_v2` tables. Apply the SQL migration before deploying new application code to an existing PostgreSQL database.

## Matching and explainability

The service uses Agent 3's lazy-loaded `intfloat/multilingual-e5-base` singleton. Both sides of pair comparisons are encoded with `query:` prefixes, normalized, and checked for the expected model name, embedding version, and 768-dimensional shape before stored embeddings are used. It does not compare or modify Agent 3's historical embeddings.

The initial configurable score is:

```text
0.50 * semantic + 0.30 * geographic + 0.15 * temporal + 0.05 * category/issue
```

Each component is bounded to `[0, 1]`; the combined score is a heuristic, not a probability. Category ID mismatches and out-of-radius or out-of-window reports are hard candidate safeguards. HIGH candidates can be grouped automatically only with sufficient semantic, geographic, temporal, and category scores plus precise location. MEDIUM candidates remain independently associated with their own newly created incident while a separate proposed association awaits officer review. Resolved/closed incidents, missing precise locations, and incomplete category data cannot qualify for automatic grouping. Comparisons use the incident's root report, not transitive member-to-member similarity.

Default category-specific values are provisional:

| Issue type | Radius | Time window |
| --- | ---: | ---: |
| Drainage / sewer | 250 m | 7 days |
| Streetlight | 80 m | 5 days |
| Water supply | 1,500 m | 3 days |
| Emergency / fire / flood | 1,000 m | 1 day |
| Other | 300 m | 3 days |

Configuration:

- `AGENT4_CLUSTER_WEIGHTS`: JSON object with `semantic`, `geographic`, `temporal`, `category` weights; normalized at runtime.
- `AGENT4_HIGH_THRESHOLD` / `AGENT4_MEDIUM_THRESHOLD`: score bands; defaults `0.78` / `0.55`.
- `AGENT4_SPATIAL_RADII_M`: JSON object keyed by category ID, category name, or normalized category name.
- `AGENT4_TEMPORAL_WINDOWS_DAYS`: same keying as the spatial configuration.
- `AGENT4_MAX_CANDIDATE_WINDOW_DAYS`: candidate retrieval lookback; default `30`.
- `AGENT4_RETRY_INTERVAL_SECONDS`: background retry period; default `15` seconds.

Coordinates are range-validated and compared with Haversine distance when both reports have valid coordinates. Otherwise, normalized locality, street, landmark, ward, taluka, and district fields are compared in that order. District- or taluka-only matches are not sufficient for automatic grouping. No coordinates are fabricated.

## Lifecycle and notification behavior

The grievance and Agent 2 decision are committed before Agent 4 runs. If the embedding model or incident-analysis database is unavailable, the grievance remains saved and the API exposes `DETECTION_UNAVAILABLE`; officer retry and a background retry worker can reprocess it.

Incident transitions are officer-authorized. `RESOLVED` requires a resolution note; resolved/closed incidents are never reopened by clustering. A later similar report is a new report with a proposed association for review. Explicit officer actions can approve, reject, move, or remove associations; each action requires a reason and is audited. No action deletes the grievance or its attachments.

For each incident status change, an atomic transaction records a propagation work item for every active association. Each work item is processed and retried independently. A per-grievance history entry records the incident update and the grievance's unchanged individual status. Incident changes do not automatically alter or close grievance statuses. Officer changes to an individual grievance status also atomically create that grievance's own outbox event, whether or not incident detection has associated it. A unique outbox idempotency key and inbox uniqueness prevent duplicate in-app events. Failed work is retried with bounded exponential delay (up to five automatic attempts); officers can request a manual retry.

The only configured notification channel is the application's in-app inbox. A published notification is labelled `AVAILABLE_IN_APP_NOT_CONFIRMED_READ`; the system does not claim the citizen has read it. No email/SMS provider is configured.

## API

Officer-only:

- `POST /agent4/analyze`
- `GET /agent4/incidents`, `GET /agent4/incidents/{incident_id}`
- `POST /agent4/incidents/{incident_id}/associate`
- `POST /agent4/incidents/{incident_id}/remove-association`
- `PATCH /agent4/incidents/{incident_id}/status`
- `GET /agent4/incidents/{incident_id}/notifications`
- `POST /agent4/notifications/retry`
- `POST /agent4/propagations/retry`
- `POST /agent4/detections/retry`

Citizen-owned or officer-authorized:

- `GET /agent4/grievances/{grievance_id}/incident`
- `GET /agent4/notifications/my` (citizens see only their own notification events)

The citizen tracking view keeps the grievance reference and status primary and presents incident status/history as a separate operational context. Officer incident management shows active reports, pending proposals, factor evidence, notification states, and association correction controls without exposing citizen names, email, or phone.

## Evaluation and limitations

Run the labelled synthetic pairwise evaluation:

```powershell
$env:PYTHONIOENCODING = "utf-8"
python backend/scripts/evaluate_agent4.py
```

The script reports candidate-detection and HIGH-only automatic-grouping precision, recall, F1, false-positive/negative rates, language-wise results, and geographic/temporal compatibility accuracy. The 18-pair synthetic evaluation was run with the configured E5 model:

| Measure | Precision | Recall | F1 |
| --- | ---: | ---: | ---: |
| Candidate detection (includes officer-review candidates) | 0.9091 | 0.9091 | 0.9091 |
| HIGH-only automatic grouping | 1.0000 | 0.5455 | 0.7059 |

The candidate false-positive/negative rates were 0.1429 / 0.0909; automatic-grouping rates were 0.0000 / 0.4545. Geographic and temporal compatibility accuracy were 0.8333 and 0.6667. Language slices are very small (English 12 pairs, English-Hindi 1, English-Marathi 1, Hindi 2, Marathi 2) and should not be interpreted as language-level production accuracy. The script prints per-pair evidence and explicitly marks the sample as non-production. These are synthetic pairwise candidate/category-and-factor results, not measured individual-case relevance, full-cluster quality, or calibrated confidence.

Current live embeddings are stored as JSON with provenance metadata and compared in Python after category/time candidate filtering, with a 500-incident cap. This avoids adding a new vector dependency and prevents incompatible-vector comparisons, but is not a PostgreSQL HNSW index; high-volume deployments should move the *new Agent 4 embeddings only* to a versioned pgvector index and run a larger labelled evaluation before adjusting thresholds. Notification delivery is in-app only.

## Tests

```powershell
python -m unittest backend/tests/test_agent4.py backend/tests/test_case_memory.py backend/tests/test_agent2.py
```
