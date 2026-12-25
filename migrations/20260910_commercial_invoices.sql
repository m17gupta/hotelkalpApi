CREATE TABLE IF NOT EXISTS commercial_invoices (
  id VARCHAR(36) PRIMARY KEY, account_id VARCHAR(36) NOT NULL REFERENCES commercial_accounts(id),
  invoice_number VARCHAR(64) NOT NULL UNIQUE, status VARCHAR(32) NOT NULL DEFAULT 'issued',
  currency VARCHAR(3) NOT NULL DEFAULT 'INR', subtotal_minor INTEGER NOT NULL DEFAULT 0,
  tax_minor INTEGER NOT NULL DEFAULT 0, total_minor INTEGER NOT NULL DEFAULT 0,
  amount_paid_minor INTEGER NOT NULL DEFAULT 0, period_start TIMESTAMPTZ, period_end TIMESTAMPTZ,
  issued_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, due_at TIMESTAMPTZ, paid_at TIMESTAMPTZ,
  bill_to_type VARCHAR(32) NOT NULL, bill_to_id VARCHAR(36) NOT NULL, recipient_json JSON NOT NULL,
  delivery_policy VARCHAR(32) NOT NULL DEFAULT 'direct', line_items_json JSON NOT NULL,
  payment_events_json JSON NOT NULL, notes TEXT, metadata_json JSON NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
