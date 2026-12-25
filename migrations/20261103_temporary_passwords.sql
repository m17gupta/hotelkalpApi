-- Apply after account-session migrations, before enabling temporary resets.
-- No existing user passwords or sessions are changed by this migration.
CREATE TABLE IF NOT EXISTS account_password_changes (
    user_id VARCHAR(36) PRIMARY KEY REFERENCES users(id),
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
