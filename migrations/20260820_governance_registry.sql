CREATE SCHEMA IF NOT EXISTS governance_registry;
CREATE TABLE IF NOT EXISTS governance_registry.assets (
  id VARCHAR(36) PRIMARY KEY, key VARCHAR(160) NOT NULL UNIQUE, kind VARCHAR(48) NOT NULL,
  name VARCHAR(255) NOT NULL, owner VARCHAR(120) NOT NULL, scope VARCHAR(48) NOT NULL DEFAULT 'platform',
  version VARCHAR(64) NOT NULL, checksum VARCHAR(64) NOT NULL, source_location TEXT NOT NULL,
  lifecycle VARCHAR(48) NOT NULL DEFAULT 'active', enabled BOOLEAN NOT NULL DEFAULT TRUE,
  environment_policy_json JSON NOT NULL, dependencies_json JSON NOT NULL, removal_strategy TEXT NOT NULL,
  metadata_json JSON NOT NULL, last_applied_at TIMESTAMPTZ, last_seen_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS governance_registry.executions (
  id VARCHAR(36) PRIMARY KEY, asset_id VARCHAR(36) NOT NULL, action VARCHAR(48) NOT NULL,
  status VARCHAR(48) NOT NULL, environment VARCHAR(64) NOT NULL, target_scope VARCHAR(160) NOT NULL DEFAULT 'all',
  checksum VARCHAR(64) NOT NULL, actor_user_id VARCHAR(36) NOT NULL, affected_records INTEGER NOT NULL DEFAULT 0,
  evidence_json JSON NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_governance_execution_replay UNIQUE(asset_id, action, checksum, target_scope)
);
CREATE INDEX IF NOT EXISTS ix_governance_assets_kind ON governance_registry.assets(kind);
CREATE INDEX IF NOT EXISTS ix_governance_assets_lifecycle ON governance_registry.assets(lifecycle);
CREATE INDEX IF NOT EXISTS ix_governance_executions_asset ON governance_registry.executions(asset_id);
