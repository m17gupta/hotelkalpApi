-- Additive delegation only. tenants.agency_id remains the primary agency.
CREATE TABLE IF NOT EXISTS agency_business_access (
  id VARCHAR(36) PRIMARY KEY,
  agency_id VARCHAR(36) NOT NULL REFERENCES agencies(id),
  tenant_id VARCHAR(36) NOT NULL REFERENCES tenants(id),
  role_name VARCHAR(120) NOT NULL DEFAULT 'tenant_staff',
  status VARCHAR(32) NOT NULL DEFAULT 'active',
  assigned_by VARCHAR(36) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_agency_business_access UNIQUE (agency_id, tenant_id)
);
CREATE INDEX IF NOT EXISTS ix_agency_business_access_agency_id ON agency_business_access (agency_id);
CREATE INDEX IF NOT EXISTS ix_agency_business_access_tenant_id ON agency_business_access (tenant_id);
