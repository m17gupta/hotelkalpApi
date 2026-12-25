-- Business-scoped device visibility for platform, agency and business admins.
CREATE TABLE IF NOT EXISTS account_session_scopes (
  session_id VARCHAR(36) NOT NULL REFERENCES account_sessions(id),
  tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id),
  last_seen_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  PRIMARY KEY (session_id, tenant_id)
);
CREATE INDEX IF NOT EXISTS ix_account_session_scopes_tenant_id ON account_session_scopes(tenant_id);
