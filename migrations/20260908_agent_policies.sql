CREATE TABLE IF NOT EXISTS agent_policies (
  id VARCHAR(160) PRIMARY KEY,
  scope_type VARCHAR(20) NOT NULL,
  scope_id VARCHAR(36) NOT NULL,
  policy_json JSON NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  updated_by VARCHAR(255) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_agent_policies_scope_type ON agent_policies(scope_type);
CREATE INDEX IF NOT EXISTS ix_agent_policies_scope_id ON agent_policies(scope_id);
-- Roll back the application adapter first. Retain policy and audit rows;
-- dropping restrictions is not a safe automatic rollback.
