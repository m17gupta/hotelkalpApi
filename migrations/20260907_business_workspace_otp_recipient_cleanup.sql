DELETE FROM business_otp_recipients
WHERE email = 'hellodeepakrai@gmail.com'
  AND created_by = 'system'
  AND updated_by = 'system';

INSERT INTO business_otp_recipients (
  id, tenant_id, email, label, active, created_by, updated_by
)
SELECT
  md5(u.tenant_id || ':' || lower(u.email)),
  u.tenant_id,
  lower(u.email),
  'Business administrator',
  TRUE,
  'system',
  'system'
FROM users u
WHERE lower(u.role) = 'tenant_admin'
  AND u.tenant_id IS NOT NULL
ON CONFLICT (tenant_id, email) DO NOTHING;
