-- Hermes AI: PostgreSQL schema (Supabase). The single source of truth for DDL.
-- Run in the Supabase SQL Editor. Every statement is idempotent: re-running the file
-- on an existing database is safe and brings an older one up to date (see the end).
-- Financial and quantity fields use NUMERIC, never floating point.

-- 1. Clients (multi-tenant ERP onboarding)
CREATE TABLE IF NOT EXISTS clients (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    code TEXT UNIQUE NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Versioned schema mapping specs (compiled JSON DSL)
CREATE TABLE IF NOT EXISTS mapping_specs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    version INT NOT NULL DEFAULT 1,
    header_fingerprint TEXT NOT NULL,
    source_columns JSONB NOT NULL,
    spec_payload JSONB NOT NULL,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (client_id, header_fingerprint, version)
);

-- 3. ERP ingestion batches and drift quarantine log
CREATE TABLE IF NOT EXISTS ingestion_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    spec_id UUID REFERENCES mapping_specs(id),
    storage_path TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    header_fingerprint TEXT,            -- NULL until the file is profiled
    status TEXT CHECK (status IN (
        'QUEUED',                       -- waiting for the arq worker
        'PROCESSING',
        'PENDING_MAPPING',
        'DRIFT_QUARANTINED',
        'COMPLETED',
        'FAILED'
    )) NOT NULL,
    error TEXT,                         -- why a FAILED batch failed
    dropped_rows JSONB,                 -- up to 20 rows the load dropped (missing required values)
    drift_report JSONB,
    draft_spec JSONB,
    rows_total INT DEFAULT 0,
    rows_loaded INT DEFAULT 0,
    execution_ms INT,                   -- full request time (storage, DB, LLM included)
    compile_ms NUMERIC(10, 2),          -- deterministic profile + Polars compile time only
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 4. Canonical normalized purchase orders
CREATE TABLE IF NOT EXISTS canonical_purchase_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    batch_id UUID REFERENCES ingestion_batches(id),
    po_number TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    sku TEXT NOT NULL,
    description TEXT,
    ordered_qty NUMERIC(12, 3) NOT NULL,
    unit_of_measure TEXT DEFAULT 'EA',
    unit_price NUMERIC(12, 2) NOT NULL,
    currency TEXT DEFAULT 'INR',
    expected_delivery_date DATE,
    status TEXT CHECK (status IN ('OPEN', 'PARTIALLY_FULFILLED', 'CLOSED')) DEFAULT 'OPEN',
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (client_id, po_number, sku)
);

-- 5. Ingested vendor invoices
CREATE TABLE IF NOT EXISTS invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    file_hash TEXT UNIQUE NOT NULL,
    storage_path TEXT NOT NULL,
    invoice_number TEXT,
    vendor_name TEXT,
    vendor_tax_id TEXT,
    po_number TEXT,
    invoice_date DATE,
    currency TEXT DEFAULT 'INR',
    subtotal NUMERIC(12, 2),
    tax_amount NUMERIC(12, 2),
    total_amount NUMERIC(12, 2),
    extraction_confidence NUMERIC(4, 3),
    status TEXT CHECK (status IN (
        'QUEUED',
        'PROCESSING',
        'AUTO_APPROVED',
        'NEEDS_REVIEW',
        'APPROVED',
        'REJECTED',
        'FAILED'
    )) NOT NULL,
    raw_extraction JSONB,               -- NULL until extracted
    error TEXT,                         -- why a FAILED invoice failed
    extraction_mode TEXT CHECK (extraction_mode IN ('TEXT', 'VISION', 'OCR')),  -- how it was read; NULL until extracted
    discrepancies JSONB DEFAULT '[]'::jsonb,
    processing_ms INT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 6. Extracted invoice line items
CREATE TABLE IF NOT EXISTS invoice_line_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID REFERENCES invoices(id) ON DELETE CASCADE,
    sku TEXT,
    description TEXT,
    qty NUMERIC(12, 3),
    unit_price NUMERIC(12, 2),
    line_total NUMERIC(12, 2),
    line_no INT                 -- position on the invoice, 0-based
);

-- 7. Human-in-the-loop audit corrections
CREATE TABLE IF NOT EXISTS audit_corrections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID REFERENCES invoices(id) ON DELETE CASCADE,
    field_path TEXT NOT NULL,
    extracted_value JSONB,
    corrected_value JSONB,
    reviewer_note TEXT,
    -- EXTRACTION_ERROR: the model misread the document. DOCUMENT_ERROR: the document
    -- itself was wrong (e.g. vendor arithmetic). Only the first counts against accuracy.
    correction_type TEXT NOT NULL DEFAULT 'EXTRACTION_ERROR'
        CHECK (correction_type IN ('EXTRACTION_ERROR', 'DOCUMENT_ERROR')),
    corrected_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes for the lookups the API runs on every request
CREATE INDEX IF NOT EXISTS idx_mapping_specs_active
    ON mapping_specs (client_id, header_fingerprint) WHERE is_active;
CREATE INDEX IF NOT EXISTS idx_batches_client_created
    ON ingestion_batches (client_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_cpo_client_po
    ON canonical_purchase_orders (client_id, UPPER(TRIM(po_number)));
CREATE INDEX IF NOT EXISTS idx_invoices_dup_key
    ON invoices (client_id, LOWER(TRIM(vendor_name)), LOWER(TRIM(invoice_number)));
CREATE INDEX IF NOT EXISTS idx_invoices_po
    ON invoices (client_id, UPPER(TRIM(po_number)));
CREATE INDEX IF NOT EXISTS idx_invoices_status_created
    ON invoices (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_line_items_invoice
    ON invoice_line_items (invoice_id);
CREATE INDEX IF NOT EXISTS idx_audit_corrections_invoice
    ON audit_corrections (invoice_id);

-- Row-Level Security: enabled on every table with NO policies, so the anon and
-- authenticated roles cannot read or write anything. FastAPI connects as the
-- postgres role, which bypasses RLS, so all traffic must go through the API.
ALTER TABLE clients                   ENABLE ROW LEVEL SECURITY;
ALTER TABLE mapping_specs             ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_batches         ENABLE ROW LEVEL SECURITY;
ALTER TABLE canonical_purchase_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoices                  ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoice_line_items        ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_corrections         ENABLE ROW LEVEL SECURITY;

-- Upgrades for databases created before the columns and statuses above existed
-- (they replace the former Alembic migrations). No-ops on a fresh database.
ALTER TABLE ingestion_batches ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE ingestion_batches ADD COLUMN IF NOT EXISTS dropped_rows JSONB;
ALTER TABLE ingestion_batches ADD COLUMN IF NOT EXISTS compile_ms NUMERIC(10, 2);
ALTER TABLE ingestion_batches ALTER COLUMN header_fingerprint DROP NOT NULL;
ALTER TABLE ingestion_batches DROP CONSTRAINT IF EXISTS ingestion_batches_status_check;
ALTER TABLE ingestion_batches ADD CONSTRAINT ingestion_batches_status_check CHECK (status IN (
    'QUEUED', 'PROCESSING', 'PENDING_MAPPING', 'DRIFT_QUARANTINED', 'COMPLETED', 'FAILED'));

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS error TEXT;
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS extraction_mode TEXT;
ALTER TABLE invoices ALTER COLUMN raw_extraction DROP NOT NULL;
ALTER TABLE invoices DROP CONSTRAINT IF EXISTS invoices_status_check;
ALTER TABLE invoices ADD CONSTRAINT invoices_status_check CHECK (status IN (
    'QUEUED', 'PROCESSING', 'AUTO_APPROVED', 'NEEDS_REVIEW', 'APPROVED', 'REJECTED', 'FAILED'));
ALTER TABLE invoices DROP CONSTRAINT IF EXISTS invoices_extraction_mode_check;
ALTER TABLE invoices ADD CONSTRAINT invoices_extraction_mode_check
    CHECK (extraction_mode IN ('TEXT', 'VISION', 'OCR'));

ALTER TABLE invoice_line_items ADD COLUMN IF NOT EXISTS line_no INT;

ALTER TABLE audit_corrections ADD COLUMN IF NOT EXISTS correction_type TEXT NOT NULL DEFAULT 'EXTRACTION_ERROR';
ALTER TABLE audit_corrections DROP CONSTRAINT IF EXISTS audit_corrections_correction_type_check;
ALTER TABLE audit_corrections ADD CONSTRAINT audit_corrections_correction_type_check
    CHECK (correction_type IN ('EXTRACTION_ERROR', 'DOCUMENT_ERROR'));

-- Optional cleanup on a database that had the removed fuzzy SKU matcher. Nothing
-- reads these columns any more; uncomment to drop them (and pgvector, if unused):
-- ALTER TABLE canonical_purchase_orders
--     DROP COLUMN IF EXISTS embedding, DROP COLUMN IF EXISTS embedded_text, DROP COLUMN IF EXISTS embedding_model;
-- DROP EXTENSION IF EXISTS vector;
