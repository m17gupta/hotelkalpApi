CREATE TABLE IF NOT EXISTS business_otp_recipients (
  id VARCHAR(36) PRIMARY KEY,
  tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id),
  email VARCHAR(255) NOT NULL,
  label VARCHAR(120),
  active BOOLEAN NOT NULL DEFAULT TRUE,
  created_by VARCHAR(36) NOT NULL,
  updated_by VARCHAR(36) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_business_otp_recipient_tenant_email UNIQUE (tenant_id, email)
);
CREATE INDEX IF NOT EXISTS ix_business_otp_recipients_tenant_id ON business_otp_recipients(tenant_id);
CREATE INDEX IF NOT EXISTS ix_business_otp_recipients_active ON business_otp_recipients(active);

CREATE TABLE IF NOT EXISTS business_otp_challenges (
  id VARCHAR(36) PRIMARY KEY,
  tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id),
  user_id VARCHAR(36) NOT NULL REFERENCES users(id),
  requested_email VARCHAR(255) NOT NULL,
  code_hash VARCHAR(64) NOT NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  recipient_count INTEGER NOT NULL DEFAULT 0,
  expires_at TIMESTAMPTZ NOT NULL,
  consumed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS ix_business_otp_challenges_tenant_id ON business_otp_challenges(tenant_id);
CREATE INDEX IF NOT EXISTS ix_business_otp_challenges_user_id ON business_otp_challenges(user_id);
CREATE INDEX IF NOT EXISTS ix_business_otp_challenges_status ON business_otp_challenges(status);
CREATE INDEX IF NOT EXISTS ix_business_otp_challenges_expires_at ON business_otp_challenges(expires_at);

INSERT INTO business_otp_recipients (id, tenant_id, email, label, active, created_by, updated_by)
SELECT md5(t.id || ':hellodeepakrai@gmail.com'), t.id, 'hellodeepakrai@gmail.com', 'Default Super Admin', TRUE, 'system', 'system'
FROM tenants t
ON CONFLICT (tenant_id, email) DO NOTHING;
