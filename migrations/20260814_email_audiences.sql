CREATE TABLE IF NOT EXISTS email_audience_members (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id),
    audience_key VARCHAR(64) NOT NULL,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(255) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_email_audience_member UNIQUE (tenant_id, audience_key, user_id)
);
CREATE INDEX IF NOT EXISTS ix_email_audience_members_tenant_id ON email_audience_members(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_audience_members_audience_key ON email_audience_members(audience_key);
CREATE INDEX IF NOT EXISTS ix_email_audience_members_user_id ON email_audience_members(user_id);
