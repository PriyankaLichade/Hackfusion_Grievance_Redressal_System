BEGIN;

CREATE TABLE IF NOT EXISTS agent5_predictions (
    id VARCHAR(36) PRIMARY KEY,
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    prediction_key VARCHAR(160) NOT NULL UNIQUE,
    department VARCHAR(255),
    category VARCHAR(255),
    category_id VARCHAR(32),
    submission_at TIMESTAMPTZ,
    sla_deadline TIMESTAMPTZ,
    elapsed_hours DOUBLE PRECISION,
    remaining_hours DOUBLE PRECISION,
    predicted_resolution_hours DOUBLE PRECISION,
    conditional_breach_estimate DOUBLE PRECISION,
    risk_score DOUBLE PRECISION,
    risk_score_type VARCHAR(48) NOT NULL DEFAULT 'STATISTICAL_ESTIMATE_NOT_CALIBRATED',
    risk_level VARCHAR(16) NOT NULL DEFAULT 'UNKNOWN',
    breach_classification VARCHAR(32) NOT NULL DEFAULT 'UNAVAILABLE',
    cohort_level VARCHAR(32),
    historical_sample_size INTEGER NOT NULL DEFAULT 0,
    historical_completed_count INTEGER NOT NULL DEFAULT 0,
    historical_censored_count INTEGER NOT NULL DEFAULT 0,
    data_reliability VARCHAR(48) NOT NULL DEFAULT 'LOW',
    prediction_method_version VARCHAR(64) NOT NULL,
    prediction_method VARCHAR(64) NOT NULL,
    explanation TEXT NOT NULL DEFAULT '',
    recommended_intervention TEXT NOT NULL DEFAULT '',
    factors_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    predicted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_agent5_prediction_risk_score
        CHECK (risk_score IS NULL OR risk_score BETWEEN 0 AND 100),
    CONSTRAINT ck_agent5_conditional_breach_estimate
        CHECK (
            conditional_breach_estimate IS NULL
            OR conditional_breach_estimate BETWEEN 0 AND 1
        )
);
CREATE INDEX IF NOT EXISTS ix_agent5_predictions_grievance_id
    ON agent5_predictions (grievance_id);
CREATE INDEX IF NOT EXISTS ix_agent5_predictions_department_time
    ON agent5_predictions (department, predicted_at);
CREATE INDEX IF NOT EXISTS ix_agent5_predictions_risk_time
    ON agent5_predictions (risk_level, predicted_at);

CREATE TABLE IF NOT EXISTS agent5_escalation_alerts (
    id VARCHAR(36) PRIMARY KEY,
    grievance_id VARCHAR(32) NOT NULL REFERENCES grievances(grievance_id),
    prediction_id VARCHAR(36) NOT NULL REFERENCES agent5_predictions(id),
    idempotency_key VARCHAR(160) NOT NULL UNIQUE,
    department VARCHAR(255),
    category VARCHAR(255),
    risk_level VARCHAR(16) NOT NULL,
    alert_type VARCHAR(32) NOT NULL,
    escalation_stage VARCHAR(48) NOT NULL,
    sla_deadline TIMESTAMPTZ NOT NULL,
    remaining_hours DOUBLE PRECISION NOT NULL,
    reason TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    recipient_role VARCHAR(48) NOT NULL,
    recipient_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    delivery_status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    delivery_note TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at TIMESTAMPTZ,
    acknowledged_at TIMESTAMPTZ,
    acknowledged_by VARCHAR(36) REFERENCES officers(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_agent5_alert_grievance_id
    ON agent5_escalation_alerts (grievance_id);
CREATE INDEX IF NOT EXISTS ix_agent5_alert_department_created
    ON agent5_escalation_alerts (department, created_at);
CREATE INDEX IF NOT EXISTS ix_agent5_alert_delivery_status
    ON agent5_escalation_alerts (delivery_status, created_at);
CREATE INDEX IF NOT EXISTS ix_agent5_alert_grievance_stage
    ON agent5_escalation_alerts (grievance_id, escalation_stage);

CREATE TABLE IF NOT EXISTS agent5_alert_events (
    id VARCHAR(36) PRIMARY KEY,
    alert_id VARCHAR(36) NOT NULL REFERENCES agent5_escalation_alerts(id),
    event_type VARCHAR(48) NOT NULL,
    actor_id VARCHAR(36) REFERENCES officers(id),
    delivery_status VARCHAR(32) NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_agent5_alert_events_alert_time
    ON agent5_alert_events (alert_id, created_at);

CREATE TABLE IF NOT EXISTS agent5_monitor_locks (
    id VARCHAR(40) PRIMARY KEY,
    lease_owner VARCHAR(36),
    lease_until TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

COMMIT;
