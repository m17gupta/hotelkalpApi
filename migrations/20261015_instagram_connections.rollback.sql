-- Application rollback preserves encrypted provider authentication and tenant ownership.
-- Do not drop instagram_connections: deleting it forces every account to reconnect.
SELECT 1;
