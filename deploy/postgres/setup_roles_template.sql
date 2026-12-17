-- Least-privilege PostgreSQL 18 role setup template for RestroMind AI production.
-- Replace CHANGE_ME_* placeholders only on the database host; never commit real passwords.

REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE ROLE restromind_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD 'CHANGE_ME_OWNER_PASSWORD';
CREATE ROLE restromind_auth  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD 'CHANGE_ME_AUTH_PASSWORD';
CREATE ROLE restromind_ro    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD 'CHANGE_ME_RO_PASSWORD';

-- Database restromind_dev is owned by restromind_owner and restored via pg_restore --no-owner --no-acl.

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO restromind_owner;
GRANT CONNECT ON DATABASE restromind_dev TO restromind_auth, restromind_ro;
GRANT USAGE ON SCHEMA public TO restromind_auth, restromind_ro;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, restromind_auth, restromind_ro;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, restromind_auth, restromind_ro;

-- Runtime tenant verification role (DATABASE_URL)
GRANT SELECT (id, tenant_code, name, base_currency, is_active) ON TABLE public.tenants TO restromind_auth;

-- Restricted SQLGlot analytics execution role (READONLY_DATABASE_URL)
-- Grants SELECT strictly on the 14 query-permitted analytics tables; excludes tenants & alembic_version.
GRANT SELECT ON TABLE
  public.aggregator_payouts,
  public.bank_accounts,
  public.bank_statement_transactions,
  public.cash_handling_accounts,
  public.cash_upi_variances,
  public.catering_invoices,
  public.daily_sales,
  public.ingestion_batches,
  public.outlets,
  public.payment_channels,
  public.petty_cash_expenses,
  public.purchase_invoices,
  public.vendor_payable_snapshots,
  public.vendors
TO restromind_ro;
