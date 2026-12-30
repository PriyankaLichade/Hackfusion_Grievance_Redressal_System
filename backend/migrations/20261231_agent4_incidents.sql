BEGIN;

CREATE TABLE IF NOT EXISTS incidents (
    id VARCHAR(36) PRIMARY KEY,
    incident_id VARCHAR(32) NOT NULL UNIQUE,
    title VARCHAR(255) NOT NULL,
    normalized_issue_description TEXT NOT NULL,
    category_id VARCHAR(16),
    category VARCHAR(255),
    subcategory VARCHAR(255),
    location VARCHAR(500),
    location_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    department VARCHAR(255),
    incident_status VARCHAR(32) NOT NULL DEFAULT 'OPEN',
    confidence_score DOUBLE PRECISION,
    clustering_method VARCHAR(64) NOT NULL DEFAULT 'SINGLE_REPORT',
    embedding_json JSONB,
    embedding_model VARCHAR(255),
    embedding_version VARCHAR(64),
    embedding_dimension INTEGER,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    incident_resolution TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_reported_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMPTZ,
    CONSTRAINT ck_incident_confidence_score
        CHECK (confidence_score IS NULL OR confidence_score BETWEEN 0 AND 1),
    CONSTRAINT ck_incident_latitude
        CHECK (latitude IS NULL OR latitude BETWEEN -90 AND 90),
    CONSTRAINT ck_incident_longitude
        CHECK (longitude IS NULL OR longitude BETWEEN -180 AND 180),
    CONSTRAINT ck_incident_embedding_dimension
        CHECK (embedding_dimension IS NULL OR embedding_dimension = 768),
    CONSTRAINT ck_incident_embedding_provenance
        CHECK (
            embedding_json IS NULL
            OR (
                jsonb_typeof(embedding_json) = 'array'
                AND jsonb_array_length(embedding_json) = 768
                AND embedding_model IS NOT NULL
                AND embedding_version IS NOT NULL
            )
        )
);

CREATE INDEX IF NOT EXISTS ix_incidents_category_status_reported
    ON incidents (category_id, incident_status, last_reported_at);
CREATE INDEX IF NOT EXISTS ix_incidents_category_id ON incidents (category_id);
CREATE INDEX IF NOT EXISTS ix_incidents_incident_status ON incidents (incident_status);
CREATE INDEX IF NOT EXISTS ix_incidents_last_reported_at ON incidents (last_reported_at);

CREATE TABLE IF NOT EXISTS incident_grievances (
    id VARCHAR(36) PRIMARY KEY,
    incident_id VARCHAR(36) NOT NULL REFERENCES incidents(id),
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    association_type VARCHAR(32) NOT NULL,
    association_status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
    association_confidence DOUBLE PRECISION,
    association_reason TEXT NOT NULL DEFAULT '',
    evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    associated_by_type VARCHAR(32) NOT NULL DEFAULT 'system',
    associated_by_id VARCHAR(36),
    associated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_incident_association_confidence
        CHECK (association_confidence IS NULL OR association_confidence BETWEEN 0 AND 1)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_incident_grievances_active_grievance
    ON incident_grievances (grievance_id) WHERE active IS TRUE;
CREATE INDEX IF NOT EXISTS ix_incident_grievances_incident_active
    ON incident_grievances (incident_id, active);
CREATE INDEX IF NOT EXISTS ix_incident_grievances_grievance
    ON incident_grievances (grievance_id);
CREATE INDEX IF NOT EXISTS ix_incident_grievances_association_status
    ON incident_grievances (association_status);

CREATE TABLE IF NOT EXISTS incident_association_history (
    id VARCHAR(36) PRIMARY KEY,
    incident_id VARCHAR(36) NOT NULL REFERENCES incidents(id),
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    association_id VARCHAR(36) REFERENCES incident_grievances(id),
    action VARCHAR(32) NOT NULL,
    actor_type VARCHAR(32) NOT NULL,
    actor_id VARCHAR(36),
    reason TEXT NOT NULL DEFAULT '',
    evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_incident_association_history_grievance
    ON incident_association_history (grievance_id, created_at);
CREATE INDEX IF NOT EXISTS ix_incident_association_history_incident
    ON incident_association_history (incident_id, created_at);

CREATE TABLE IF NOT EXISTS incident_detections (
    id VARCHAR(36) PRIMARY KEY,
    grievance_id VARCHAR(32) NOT NULL UNIQUE REFERENCES grievances(grievance_id),
    status VARCHAR(32) NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ,
    result_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error VARCHAR(255),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_incident_detections_status ON incident_detections (status);

CREATE TABLE IF NOT EXISTS incident_status_propagations (
    id VARCHAR(36) PRIMARY KEY,
    event_id VARCHAR(36) NOT NULL,
    incident_id VARCHAR(36) NOT NULL REFERENCES incidents(id),
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    incident_status VARCHAR(32) NOT NULL,
    actor_id VARCHAR(36) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    processed_at TIMESTAMPTZ,
    CONSTRAINT uq_incident_propagation_event_grievance UNIQUE (event_id, grievance_id)
);
CREATE INDEX IF NOT EXISTS ix_incident_propagations_retry
    ON incident_status_propagations (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_incident_status_propagations_status
    ON incident_status_propagations (status);
CREATE INDEX IF NOT EXISTS ix_incident_status_propagations_event_id
    ON incident_status_propagations (event_id);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id VARCHAR(36) PRIMARY KEY,
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    citizen_id VARCHAR(36) NOT NULL REFERENCES citizens(id),
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    incident_id VARCHAR(36) REFERENCES incidents(id),
    event_type VARCHAR(64) NOT NULL,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error VARCHAR(255),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    available_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_retry
    ON notification_outbox (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_citizen
    ON notification_outbox (citizen_id, created_at);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_status
    ON notification_outbox (status);

CREATE TABLE IF NOT EXISTS notification_inbox (
    id VARCHAR(36) PRIMARY KEY,
    outbox_id VARCHAR(36) NOT NULL UNIQUE REFERENCES notification_outbox(id),
    citizen_id VARCHAR(36) NOT NULL REFERENCES citizens(id),
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    incident_id VARCHAR(36) REFERENCES incidents(id),
    title VARCHAR(255) NOT NULL,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_notification_inbox_citizen
    ON notification_inbox (citizen_id, created_at);

CREATE TABLE IF NOT EXISTS agent4_locks (
    id VARCHAR(32) PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 0
);

COMMIT;
