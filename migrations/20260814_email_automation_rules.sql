BEGIN;

CREATE TABLE IF NOT EXISTS email_automation_rules (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  rule_key varchar(120) NOT NULL,
  name varchar(160) NOT NULL,
  event_name varchar(120) NOT NULL,
  state varchar(32) NOT NULL DEFAULT 'draft'
    CHECK (state IN ('draft','observe','suspended','retired')),
  current_revision_id varchar(36),
  created_by varchar(255) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_automation_tenant_key UNIQUE (tenant_id,rule_key)
);
CREATE INDEX IF NOT EXISTS ix_email_automation_rules_tenant_id ON email_automation_rules(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_automation_rules_event_name ON email_automation_rules(event_name);
CREATE INDEX IF NOT EXISTS ix_email_automation_rules_state ON email_automation_rules(state);

CREATE TABLE IF NOT EXISTS email_automation_revisions (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  rule_id varchar(36) NOT NULL REFERENCES email_automation_rules(id),
  version integer NOT NULL CHECK (version > 0),
  status varchar(32) NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','superseded')),
  mode varchar(32) NOT NULL DEFAULT 'observe_only' CHECK (mode='observe_only'),
  template_id varchar(80) NOT NULL,
  template_revision_id varchar(80) NOT NULL,
  template_checksum varchar(80) NOT NULL,
  connection_policy varchar(64) NOT NULL CHECK (connection_policy IN ('business_only','business_then_fixed_default')),
  audience_policy_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  conditions_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  checksum varchar(80) NOT NULL,
  change_summary varchar(500) NOT NULL,
  created_by varchar(255) NOT NULL,
  approved_by varchar(255),
  approved_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_automation_revision_version UNIQUE (rule_id,version)
);
CREATE INDEX IF NOT EXISTS ix_email_automation_revisions_tenant_id ON email_automation_revisions(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_automation_revisions_rule_id ON email_automation_revisions(rule_id);

CREATE TABLE IF NOT EXISTS email_automation_observations (
  id varchar(36) PRIMARY KEY,
  tenant_id varchar(36) NOT NULL REFERENCES tenants(id),
  rule_id varchar(36) NOT NULL REFERENCES email_automation_rules(id),
  revision_id varchar(36) NOT NULL REFERENCES email_automation_revisions(id),
  source_event_id varchar(36) NOT NULL REFERENCES outbox_events(id),
  outcome varchar(32) NOT NULL CHECK (outcome IN ('matched','skipped','blocked')),
  reason_code varchar(80) NOT NULL,
  evidence_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_email_automation_observation_event UNIQUE (revision_id,source_event_id)
);
CREATE INDEX IF NOT EXISTS ix_email_automation_observations_tenant_id ON email_automation_observations(tenant_id);
CREATE INDEX IF NOT EXISTS ix_email_automation_observations_rule_id ON email_automation_observations(rule_id);
CREATE INDEX IF NOT EXISTS ix_email_automation_observations_source_event_id ON email_automation_observations(source_event_id);

COMMIT;
