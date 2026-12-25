-- Application rollback is intentionally non-destructive. Stop producing or
-- consuming dispatch intents, but retain idempotency, encrypted audience data,
-- template lineage and audit evidence for investigation and safe resumption.
SELECT 1;
