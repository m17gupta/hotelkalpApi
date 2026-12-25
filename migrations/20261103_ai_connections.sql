-- Additive shared AI connection/job records. No wallets or credentials are seeded.

BEGIN;


CREATE TABLE IF NOT EXISTS ai_connections (
	id VARCHAR(36) NOT NULL,
	tenant_id VARCHAR(36) NOT NULL,
	owner_id VARCHAR(36) NOT NULL,
	ownership VARCHAR(16) NOT NULL,
	authorized_users JSON NOT NULL,
	display_name VARCHAR(120) NOT NULL,
	provider VARCHAR(32) NOT NULL,
	project_label VARCHAR(120) NOT NULL,
	state VARCHAR(24) NOT NULL,
	credential_envelope TEXT,
	credential_revision INTEGER NOT NULL,
	version INTEGER NOT NULL,
	models JSON NOT NULL,
	verified_at TIMESTAMP WITH TIME ZONE,
	verification_message VARCHAR(255),
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;

CREATE INDEX IF NOT EXISTS ix_ai_connections_tenant_id ON ai_connections (tenant_id);


CREATE TABLE IF NOT EXISTS ai_capability_defaults (
	id VARCHAR(36) NOT NULL,
	tenant_id VARCHAR(36) NOT NULL,
	scope_key VARCHAR(48) NOT NULL,
	capability VARCHAR(16) NOT NULL,
	selection JSON NOT NULL,
	version INTEGER NOT NULL,
	updated_by VARCHAR(36) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_ai_default_scope_capability UNIQUE (tenant_id, scope_key, capability),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
)

;

CREATE INDEX IF NOT EXISTS ix_ai_capability_defaults_tenant_id ON ai_capability_defaults (tenant_id);


CREATE TABLE IF NOT EXISTS ai_generation_jobs (
	id VARCHAR(36) NOT NULL,
	tenant_id VARCHAR(36) NOT NULL,
	actor_id VARCHAR(36) NOT NULL,
	idempotency_key VARCHAR(120) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	purpose VARCHAR(120) NOT NULL,
	capability VARCHAR(16) NOT NULL,
	selection JSON NOT NULL,
	prompt TEXT NOT NULL,
	status VARCHAR(32) NOT NULL,
	reservation_id VARCHAR(36),
	usage JSON NOT NULL,
	provider_request_id VARCHAR(255),
	error_code VARCHAR(48),
	started_at TIMESTAMP WITH TIME ZONE,
	finished_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_ai_job_actor_key UNIQUE (tenant_id, actor_id, idempotency_key),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id),
	FOREIGN KEY(reservation_id) REFERENCES credit_reservations (id)
)

;

CREATE INDEX IF NOT EXISTS ix_ai_generation_jobs_actor_id ON ai_generation_jobs (actor_id);

CREATE INDEX IF NOT EXISTS ix_ai_generation_jobs_status ON ai_generation_jobs (status);

CREATE INDEX IF NOT EXISTS ix_ai_generation_jobs_tenant_id ON ai_generation_jobs (tenant_id);


CREATE TABLE IF NOT EXISTS ai_generation_outputs (
	id VARCHAR(36) NOT NULL,
	tenant_id VARCHAR(36) NOT NULL,
	job_id VARCHAR(36) NOT NULL,
	mime_type VARCHAR(64) NOT NULL,
	content BYTEA NOT NULL,
	sha256 VARCHAR(64) NOT NULL,
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(tenant_id) REFERENCES tenants (id),
	FOREIGN KEY(job_id) REFERENCES ai_generation_jobs (id)
)

;

CREATE INDEX IF NOT EXISTS ix_ai_generation_outputs_job_id ON ai_generation_outputs (job_id);

CREATE INDEX IF NOT EXISTS ix_ai_generation_outputs_tenant_id ON ai_generation_outputs (tenant_id);

COMMIT;
