BEGIN;

CREATE TABLE IF NOT EXISTS email_connections (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  purpose varchar(32) NOT NULL DEFAULT 'transactional',
  provider_key varchar(32) NOT NULL DEFAULT 'smtp',
  display_name varchar(120) NOT NULL,
  state varchar(32) NOT NULL DEFAULT 'draft'
    CHECK (state IN ('draft','testing','verified','active','degraded','suspended','revoked')),
  host varchar(255) NOT NULL,
  port integer NOT NULL CHECK (port IN (465,587,2525)),
  encryption varchar(16) NOT NULL DEFAULT 'STARTTLS'
    CHECK (encryption IN ('STARTTLS','SSL')),
  username varchar(255),
  from_email varchar(255) NOT NULL,
  from_name varchar(255),
  credential_ref varchar(160),
  created_by varchar(255) NOT NULL,
  verified_at timestamptz,
  activated_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_connection_tenant_purpose_name
    UNIQUE (tenant_id,purpose,display_name)
);

CREATE INDEX IF NOT EXISTS ix_email_connections_tenant_id
  ON email_connections(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_connections_state
  ON email_connections(state);
CREATE UNIQUE INDEX IF NOT EXISTS uq_email_connection_one_active_purpose
  ON email_connections(tenant_id,purpose)
  WHERE state='active';

CREATE TABLE IF NOT EXISTS email_connection_credentials (
  credential_ref varchar(160) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  connection_id varchar(36) NOT NULL UNIQUE REFERENCES email_connections(id),
  ciphertext text NOT NULL,
  key_version integer NOT NULL DEFAULT 1 CHECK (key_version > 0),
  rotated_by varchar(255) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_email_connection_credentials_tenant_id
  ON email_connection_credentials(tenant_id);

CREATE TABLE IF NOT EXISTS email_connection_verifications (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  connection_id varchar(36) NOT NULL REFERENCES email_connections(id),
  check_type varchar(32) NOT NULL,
  outcome varchar(32) NOT NULL CHECK (outcome IN ('passed','failed')),
  evidence_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  checked_by varchar(255) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_email_connection_verifications_tenant_id
  ON email_connection_verifications(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_connection_verifications_connection_id
  ON email_connection_verifications(connection_id);

COMMIT;
