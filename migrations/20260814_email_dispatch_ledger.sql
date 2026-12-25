BEGIN;

CREATE TABLE IF NOT EXISTS email_dispatches (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  source_event_id varchar(36) NOT NULL REFERENCES outbox_events(id),
  event_name varchar(120) NOT NULL,
  idempotency_key varchar(200) NOT NULL,
  intent_hash varchar(80) NOT NULL,
  template_id varchar(80) NOT NULL,
  template_revision_id varchar(80) NOT NULL,
  template_checksum varchar(80) NOT NULL,
  connection_policy varchar(64) NOT NULL,
  audience_policy_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  recipient_hashes_json jsonb NOT NULL DEFAULT '[]'::jsonb,
  recipient_ciphertext text NOT NULL,
  context_ciphertext text NOT NULL,
  status varchar(32) NOT NULL DEFAULT 'staged'
    CHECK (status IN ('staged','queued','leased','accepted','retry_wait','failed','suppressed','cancelled','delivered','deferred','bounced','complained','rejected')),
  attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 10),
  next_attempt_at timestamptz,
  last_error_code varchar(80),
  created_by varchar(255) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_dispatch_tenant_idempotency UNIQUE (tenant_id,idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_email_dispatches_tenant_id ON email_dispatches(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_dispatches_source_event_id ON email_dispatches(source_event_id);
CREATE INDEX IF NOT EXISTS ix_email_dispatches_event_name ON email_dispatches(event_name);
CREATE INDEX IF NOT EXISTS ix_email_dispatches_status ON email_dispatches(status);

COMMIT;
