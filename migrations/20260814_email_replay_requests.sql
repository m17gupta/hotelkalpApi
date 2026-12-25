BEGIN;

CREATE TABLE IF NOT EXISTS email_replay_requests (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  original_dispatch_id varchar(36) NOT NULL REFERENCES email_dispatches(id),
  replay_key varchar(160) NOT NULL,
  state varchar(32) NOT NULL DEFAULT 'requested'
    CHECK (state IN ('requested','completed','rejected')),
  reason varchar(500) NOT NULL,
  requested_by varchar(255) NOT NULL,
  approved_by varchar(255),
  approved_at timestamptz,
  new_dispatch_id varchar(36) REFERENCES email_dispatches(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_replay_tenant_key UNIQUE (tenant_id,replay_key)
);
CREATE INDEX IF NOT EXISTS ix_email_replay_requests_tenant_id ON email_replay_requests(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_replay_requests_original_dispatch_id ON email_replay_requests(original_dispatch_id);
CREATE INDEX IF NOT EXISTS ix_email_replay_requests_state ON email_replay_requests(state);

COMMIT;
