-- Application rollback is intentionally non-destructive.
-- Stop using the governed resolver and preserve connection, credential rotation,
-- verification and audit evidence. Removal requires a separate backup-backed
-- data-retention decision; this rollback therefore performs no DROP statements.
SELECT 1;
