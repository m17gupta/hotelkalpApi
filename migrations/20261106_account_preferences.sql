-- Account-owned favourites. This table grants no business access.
CREATE TABLE IF NOT EXISTS account_preferences (
  user_id VARCHAR(36) PRIMARY KEY REFERENCES users(id),
  favourite_business_ids JSON NOT NULL DEFAULT '[]',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
