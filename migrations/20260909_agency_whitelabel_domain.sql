-- Add agency white-label domain and Nginx configuration metadata.
ALTER TABLE agencies ADD COLUMN IF NOT EXISTS whitelabel_domain VARCHAR(255) DEFAULT NULL;
ALTER TABLE agencies ADD COLUMN IF NOT EXISTS whitelabel_domains JSONB DEFAULT '[]'::jsonb;
ALTER TABLE agencies ADD COLUMN IF NOT EXISTS whitelabel_nginx_config_filename VARCHAR(160) DEFAULT NULL;
