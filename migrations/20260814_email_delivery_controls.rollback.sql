-- Application rollback is intentionally non-destructive. Stop workers and
-- receipt ingestion, but preserve attempts, provider evidence and suppressions.
SELECT 1;
