BEGIN;

CREATE TABLE IF NOT EXISTS email_dispatch_attempts (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  dispatch_id varchar(36) NOT NULL REFERENCES email_dispatches(id),
  attempt_number integer NOT NULL CHECK (attempt_number > 0),
  state varchar(32) NOT NULL DEFAULT 'leased'
    CHECK (state IN ('leased','accepted','retryable_failure','terminal_failure','lease_expired')),
  lease_token_hash varchar(80) NOT NULL,
  connection_source varchar(32),
  connection_id varchar(36),
  provider_message_id_hash varchar(80),
  error_code varchar(80),
  retryable boolean,
  completed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_dispatch_attempt_number UNIQUE (dispatch_id,attempt_number)
);
CREATE INDEX IF NOT EXISTS ix_email_dispatch_attempts_tenant_id ON email_dispatch_attempts(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_dispatch_attempts_dispatch_id ON email_dispatch_attempts(dispatch_id);
CREATE INDEX IF NOT EXISTS ix_email_dispatch_attempts_provider_message_id_hash ON email_dispatch_attempts(provider_message_id_hash);

CREATE TABLE IF NOT EXISTS email_delivery_receipts (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  dispatch_id varchar(36) NOT NULL REFERENCES email_dispatches(id),
  attempt_id varchar(36) NOT NULL REFERENCES email_dispatch_attempts(id),
  provider_key varchar(32) NOT NULL,
  provider_event_id_hash varchar(80) NOT NULL,
  receipt_type varchar(32) NOT NULL
    CHECK (receipt_type IN ('delivered','deferred','bounced','complained','rejected')),
  occurred_at timestamptz NOT NULL,
  evidence_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_receipt_provider_event UNIQUE (tenant_id,provider_key,provider_event_id_hash)
);
CREATE INDEX IF NOT EXISTS ix_email_delivery_receipts_tenant_id ON email_delivery_receipts(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_delivery_receipts_dispatch_id ON email_delivery_receipts(dispatch_id);
CREATE INDEX IF NOT EXISTS ix_email_delivery_receipts_attempt_id ON email_delivery_receipts(attempt_id);

CREATE TABLE IF NOT EXISTS email_suppressions (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  recipient_hash varchar(80) NOT NULL,
  reason_code varchar(32) NOT NULL
    CHECK (reason_code IN ('manual','hard_bounce','complaint','unsubscribe','policy')),
  source varchar(32) NOT NULL,
  active boolean NOT NULL DEFAULT true,
  expires_at timestamptz,
  created_by varchar(255) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_suppression_recipient UNIQUE (tenant_id,recipient_hash)
);
CREATE INDEX IF NOT EXISTS ix_email_suppressions_tenant_id ON email_suppressions(tenant_id);

COMMIT;
