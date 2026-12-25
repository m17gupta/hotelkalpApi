-- Apply to the control database before deploying the Instagram session endpoints.
-- No legacy unowned sessions are automatically assigned to a tenant.
CREATE TABLE IF NOT EXISTS instagram_connections (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    username VARCHAR(30) NOT NULL,
    session_data TEXT,
    browser_data TEXT,
    status VARCHAR(32) NOT NULL DEFAULT 'reconnect_required',
    last_verified_at DOUBLE PRECISION,
    challenge_hash VARCHAR(64),
    challenge_user_id VARCHAR(36),
    challenge_expires_at DOUBLE PRECISION,
    challenge_attempts INTEGER NOT NULL DEFAULT 0,
    lease_owner VARCHAR(36),
    lease_expires_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    CONSTRAINT uq_instagram_tenant_username UNIQUE (tenant_id, username)
);
CREATE INDEX IF NOT EXISTS ix_instagram_connections_tenant_id ON instagram_connections(tenant_id);
