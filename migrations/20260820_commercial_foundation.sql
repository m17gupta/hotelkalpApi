CREATE TABLE IF NOT EXISTS commercial_plans (
  id VARCHAR(36) PRIMARY KEY, code VARCHAR(120) NOT NULL UNIQUE, name VARCHAR(255) NOT NULL,
  audience VARCHAR(32) NOT NULL, billing_interval VARCHAR(32) NOT NULL DEFAULT 'month',
  price_minor INTEGER NOT NULL DEFAULT 0, currency VARCHAR(3) NOT NULL DEFAULT 'INR',
  included_credits INTEGER NOT NULL DEFAULT 0, entitlements_json JSON NOT NULL,
  quotas_json JSON NOT NULL, status VARCHAR(32) NOT NULL DEFAULT 'draft', version INTEGER NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS commercial_accounts (
  id VARCHAR(36) PRIMARY KEY, owner_type VARCHAR(32) NOT NULL, owner_id VARCHAR(36) NOT NULL,
  plan_id VARCHAR(36) REFERENCES commercial_plans(id), status VARCHAR(32) NOT NULL DEFAULT 'active',
  billing_mode VARCHAR(32) NOT NULL DEFAULT 'subscription', currency VARCHAR(3) NOT NULL DEFAULT 'INR',
  entitlement_overrides_json JSON NOT NULL, quota_overrides_json JSON NOT NULL, metadata_json JSON NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_commercial_account_owner UNIQUE(owner_type, owner_id)
);
CREATE TABLE IF NOT EXISTS commercial_service_profiles (
  id VARCHAR(36) PRIMARY KEY, account_id VARCHAR(36) NOT NULL REFERENCES commercial_accounts(id),
  service_type VARCHAR(32) NOT NULL, profile_code VARCHAR(120) NOT NULL, status VARCHAR(32) NOT NULL DEFAULT 'draft',
  recurring_price_minor INTEGER NOT NULL DEFAULT 0, currency VARCHAR(3) NOT NULL DEFAULT 'INR',
  included_json JSON NOT NULL, overage_rates_json JSON NOT NULL, approval_required BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_commercial_service_account_type UNIQUE(account_id, service_type)
);
CREATE TABLE IF NOT EXISTS credit_wallets (
  id VARCHAR(36) PRIMARY KEY, account_id VARCHAR(36) NOT NULL UNIQUE REFERENCES commercial_accounts(id),
  unit VARCHAR(32) NOT NULL DEFAULT 'kalp_credit', available_balance INTEGER NOT NULL DEFAULT 0,
  reserved_balance INTEGER NOT NULL DEFAULT 0, lifetime_granted INTEGER NOT NULL DEFAULT 0,
  lifetime_consumed INTEGER NOT NULL DEFAULT 0, status VARCHAR(32) NOT NULL DEFAULT 'active',
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS credit_reservations (
  id VARCHAR(36) PRIMARY KEY, wallet_id VARCHAR(36) NOT NULL REFERENCES credit_wallets(id),
  idempotency_key VARCHAR(160) NOT NULL, capability_code VARCHAR(160) NOT NULL,
  reference_type VARCHAR(64) NOT NULL, reference_id VARCHAR(160) NOT NULL,
  reserved_amount INTEGER NOT NULL, consumed_amount INTEGER NOT NULL DEFAULT 0,
  status VARCHAR(32) NOT NULL DEFAULT 'reserved', requested_by VARCHAR(36) NOT NULL,
  metadata_json JSON NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_credit_reservation_wallet_key UNIQUE(wallet_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS credit_ledger_entries (
  id VARCHAR(36) PRIMARY KEY, wallet_id VARCHAR(36) NOT NULL REFERENCES credit_wallets(id), sequence INTEGER NOT NULL,
  entry_type VARCHAR(32) NOT NULL, amount INTEGER NOT NULL, available_after INTEGER NOT NULL,
  reserved_after INTEGER NOT NULL, idempotency_key VARCHAR(160) NOT NULL,
  reservation_id VARCHAR(36) REFERENCES credit_reservations(id), capability_code VARCHAR(160),
  reference_type VARCHAR(64) NOT NULL, reference_id VARCHAR(160) NOT NULL, actor_user_id VARCHAR(36) NOT NULL,
  metadata_json JSON NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_credit_ledger_wallet_sequence UNIQUE(wallet_id, sequence),
  CONSTRAINT uq_credit_ledger_wallet_key UNIQUE(wallet_id, idempotency_key)
);
