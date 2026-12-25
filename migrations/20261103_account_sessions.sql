-- Apply before deploying staff-session tracking. No historical sessions are imported.
CREATE TABLE IF NOT EXISTS account_credential_states (
  user_id VARCHAR(36) PRIMARY KEY REFERENCES users(id),
  legacy_tokens_revoked BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS account_sessions (
  id VARCHAR(36) PRIMARY KEY,
  token_digest VARCHAR(64) NOT NULL UNIQUE,
  user_id VARCHAR(36) NOT NULL REFERENCES users(id),
  credential_revision VARCHAR(64) NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  revoked_at TIMESTAMPTZ,
  ip_address VARCHAR(45),
  user_agent VARCHAR(500),
  access_surface VARCHAR(80),
  last_tenant_id VARCHAR(36),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_account_sessions_token_digest ON account_sessions(token_digest);
CREATE INDEX IF NOT EXISTS ix_account_sessions_user_id ON account_sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_account_sessions_expires_at ON account_sessions(expires_at);
