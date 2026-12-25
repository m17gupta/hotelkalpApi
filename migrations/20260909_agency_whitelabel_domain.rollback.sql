-- Rollback agency white-label domain and Nginx configuration metadata.
ALTER TABLE agencies DROP COLUMN IF EXISTS whitelabel_nginx_config_filename;
ALTER TABLE agencies DROP COLUMN IF EXISTS whitelabel_domains;
ALTER TABLE agencies DROP COLUMN IF EXISTS whitelabel_domain;
