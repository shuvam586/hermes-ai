# HermesRecon AI — Technical Specification & Implementation Guide

## 1. Overview & Problem Statement
**HermesRecon AI** is an adaptive data onboarding and invoice reconciliation engine designed to automate messy enterprise ingestion and financial auditing.

In real-world enterprise deployments, data integration stalls because every customer exports Purchase Orders (POs) from different legacy ERPs (SAP, Tally, NetSuite, custom spreadsheets) with cryptic headers, mixed date formats, and inconsistent units, while vendors submit PDF invoices across dozens of disparate templates.

HermesRecon AI solves both problems in a unified pipeline:
1. **Zero-Config Customer Data Onboarding:** Profiles arbitrary client ERP exports (`.csv`, `.xlsx`, `.json`), infers canonical schema mappings and cleaning rules via NVIDIA NIM structured outputs (strict JSON schema), and compiles human-approved mappings into versioned, deterministic Polars pipelines that execute recurring batches in milliseconds with zero LLM overhead.
2. **Automated Drift Detection & Self-Healing:** Detects structural or semantic upstream schema drift (renamed columns, shifted date formats, null spikes), quarantines broken batches in Supabase Storage, and generates targeted `v2` schema patches for one-click operator recovery.
3. **3-Way Invoice Reconciliation:** Parses digital and scanned vendor PDFs via hybrid text/vision extraction and cross-checks them against normalized Purchase Orders using deterministic Python (`Decimal`) and SQL rules to catch arithmetic errors, duplicates, overbilling, and price variances before routing exceptions to a split-screen React operator console.

---

## 2. System Architecture

```text
====================================================================================================
PART 1: ADAPTIVE ERP ONBOARDING & SELF-HEALING SCHEMA MAPPER
====================================================================================================

[Client ERP Export: CSV / XLSX / JSON]
       │
       ├──► Upload raw file to Supabase Storage (`hermes-docs/erp-batches/...`)
       ▼
1. Header Detection & Schema Fingerprinting (SHA-256 of normalized sorted headers)
       │
       ├──► [MATCH: Active MappingSpec v1]
       │           │
       │           ▼
       │    2a. Deterministic Polars Compiler (Zero LLM calls)
       │           │
       │           ├──► [Coercion Nulls <= 5%] ──► Upsert `canonical_purchase_orders`
       │           │
       │           └──► [Semantic Drift > 5% Nulls] ──► Quarantine Batch ──┐
       │                                                                   │
       ├──► [PARTIAL MATCH > 60% Header Overlap: Structural Drift] ────────┤
       │                                                                   ▼
       └──► [NO MATCH: Cold Start] ──► Statistical Profiler ──► NVIDIA NIM Patch / Draft Mapper
                                                                           │
                                                                           ▼
                                                           [React Mapping Studio & Diff UI]
                                                                           │
                                                                           ▼
                                                            Save `MappingSpec` & Replay Batch

====================================================================================================
PART 2: MULTI-LAYOUT PDF EXTRACTION & 3-WAY RECONCILIATION
====================================================================================================

[Vendor PDF Invoice Upload]
       │
       ├──► SHA-256 Idempotency Check & Upload to Supabase Storage (`hermes-docs/invoices/...`)
       ▼
3. Hybrid Extraction Router (`PyMuPDF` text density check -> NVIDIA NIM Structured Outputs)
       │
       ▼
4. Deterministic Reconciliation Engine (Pure Python `Decimal` + PostgreSQL Joins)
   ├── Math check (`qty * unit_price == line_total`, `subtotal + tax == total`)
   ├── Duplicate check (`vendor_name` + `invoice_number`)
   ├── PO status check (`OPEN` vs `CLOSED` / `NOT_FOUND`)
   ├── Price variance check (`<= 2.0%` tolerance against canonical PO)
   └── Cumulative quantity check (supports split-shipment partial fulfillment)
       │
       ├──► [0 Discrepancies & Confidence >= 0.85] ──► `AUTO_APPROVED`
       │
       └──► [Discrepancies Found] ──► `NEEDS_REVIEW` ──► [React Split-Screen Reviewer]
                                                                    │
                                                                    ▼
                                                    Operator Override -> `audit_corrections`
```

---

## 3. Tech Stack & Dependencies

### Core Stack
* **Backend Framework:** Python 3.11+, FastAPI, Pydantic v2
* **Data Processing:** Polars (`fastexcel` + `openpyxl` for `.xlsx` support), Python `decimal.Decimal`
* **Database & Storage:** Supabase (PostgreSQL + Private Storage Bucket), SQLAlchemy (Async), `asyncpg`, `psycopg` (binary), Alembic
* **AI & Document Parsing:** **NVIDIA NIM** (primary LLM provider) via the `openai` SDK against its OpenAI-compatible API (strict JSON-schema structured outputs), `PyMuPDF` (`fitz`)
* **Frontend:** React, TypeScript, Vite, Tailwind CSS, Lucide Icons
* **Benchmarking & Testing:** `reportlab`, `pytest`, `httpx`

### `backend/requirements.txt`
```txt
fastapi>=0.115.0
uvicorn[standard]>=0.32.0
python-multipart>=0.0.12
pydantic>=2.9.0
pydantic-settings>=2.6.0
polars>=2.2.0
fastexcel>=0.12.0
openpyxl>=3.1.5
sqlalchemy[asyncio]>=2.0.36
asyncpg>=0.30.0
psycopg[binary]>=3.2.3
alembic>=1.14.0
supabase>=2.34.0
openai>=1.55.0
pymupdf>=1.24.14
reportlab>=4.2.5
python-dotenv>=1.0.1
httpx>=0.27.2
pytest>=8.3.3
pytest-asyncio>=0.24.0
```

---

## 4. Supabase Configuration & Database Schema

### 4.1 Environment & Connection Notes
Create a `.env` file in the repo root (the API and scripts are run from there; see `README.md`):
```env
SUPABASE_URL=https://<your-project-ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=<your-service-role-key>
SUPABASE_BUCKET=hermes-docs

# Use Session Pooler (port 5432) for persistent FastAPI server
DATABASE_URL=postgresql+asyncpg://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
DIRECT_URL=postgresql+psycopg://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres

# NVIDIA NIM (OpenAI-compatible) — primary LLM provider
NVIDIA_API_KEY=<your-nvidia-api-key>
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
NIM_TEXT_MODEL=nvidia/nemotron-3.5-bolt-e4b
NIM_VISION_MODEL=nvidia/nemotron-3-nano-omni-30b-a3b-reasoning
```
* **Storage Setup:** Create a **private** bucket named `hermes-docs` in Supabase Storage with two logical folder prefixes: `erp-batches/` and `invoices/`.
* **Connection Pooler Note:** If deploying FastAPI on a serverless platform using Supabase's **Transaction Pooler (port `6543`)**, pass `connect_args={"statement_cache_size": 0}` in `create_async_engine()` to avoid `asyncpg` prepared-statement collisions under PgBouncer.
* **Security:** Enable Row-Level Security (RLS) on all tables in Supabase with no public anon policies so external client keys cannot query tables directly; all traffic flows through FastAPI.

### 4.2 PostgreSQL Schema (`schema.sql`)
Use `NUMERIC(12, 2)` / `NUMERIC(12, 3)` for all financial and quantity fields—never floating-point types.

```sql
-- 1. Clients (Multi-tenant ERP onboarding)
CREATE TABLE clients (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    code TEXT UNIQUE NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Versioned Schema Mapping Specs (Compiled JSON DSL)
CREATE TABLE mapping_specs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    version INT NOT NULL DEFAULT 1,
    header_fingerprint TEXT NOT NULL,
    source_columns JSONB NOT NULL,      -- List of raw source header names
    spec_payload JSONB NOT NULL,        -- Column mappings, transform chains, constants
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (client_id, header_fingerprint, version)
);

-- 3. ERP Ingestion Batches & Drift Quarantine Log
CREATE TABLE ingestion_batches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    spec_id UUID REFERENCES mapping_specs(id),
    storage_path TEXT NOT NULL,         -- e.g., erp-batches/<client_id>/<batch_id>.xlsx
    original_filename TEXT NOT NULL,
    header_fingerprint TEXT NOT NULL,
    status TEXT CHECK (status IN (
        'PENDING_MAPPING',
        'DRIFT_QUARANTINED',
        'COMPLETED',
        'FAILED'
    )) NOT NULL,
    drift_report JSONB,                 -- Details on missing/renamed cols or null spikes
    draft_spec JSONB,                   -- Proposed v1 or v2 patch awaiting operator approval
    rows_total INT DEFAULT 0,
    rows_loaded INT DEFAULT 0,
    execution_ms INT,
    compile_ms NUMERIC(10, 2),          -- deterministic profile + Polars compile time only (migration 0002)
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 4. Canonical Normalized Purchase Orders (Single Source of Truth)
CREATE TABLE canonical_purchase_orders (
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

-- 5. Ingested Vendor Invoices
CREATE TABLE invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id UUID REFERENCES clients(id) ON DELETE CASCADE,
    file_hash TEXT UNIQUE NOT NULL,     -- SHA-256 idempotency key
    storage_path TEXT NOT NULL,         -- e.g., invoices/<sha256>.pdf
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
        'AUTO_APPROVED',
        'NEEDS_REVIEW',
        'APPROVED',
        'REJECTED'
    )) NOT NULL,
    raw_extraction JSONB NOT NULL,
    discrepancies JSONB DEFAULT '[]'::jsonb,
    processing_ms INT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 6. Extracted Invoice Line Items
CREATE TABLE invoice_line_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID REFERENCES invoices(id) ON DELETE CASCADE,
    sku TEXT,
    description TEXT,
    qty NUMERIC(12, 3),
    unit_price NUMERIC(12, 2),
    line_total NUMERIC(12, 2)
);

-- 7. Human-in-the-Loop Audit & Golden Eval Corrections
CREATE TABLE audit_corrections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id UUID REFERENCES invoices(id) ON DELETE CASCADE,
    field_path TEXT NOT NULL,           -- e.g., "line_items[0].unit_price"
    extracted_value JSONB,
    corrected_value JSONB,
    reviewer_note TEXT,
    correction_type TEXT NOT NULL DEFAULT 'EXTRACTION_ERROR'
        CHECK (correction_type IN ('EXTRACTION_ERROR', 'DOCUMENT_ERROR')),  -- migration 0002
    corrected_at TIMESTAMPTZ DEFAULT NOW()
);
```

---

## 5. Repository Structure

```text
hermesrecon-ai/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                 # FastAPI entrypoint, CORS, router registration
│   │   ├── config.py               # Pydantic BaseSettings loading .env
│   │   ├── db.py                   # Async SQLAlchemy engine & session dependency
│   │   ├── storage.py              # Supabase Storage wrapper (upload, download, signed URL)
│   │   ├── models.py               # SQLAlchemy ORM models
│   │   ├── schemas.py              # Pydantic DSL, MappingSpec, ExtractedInvoice, Discrepancy
│   │   ├── profiler.py             # Header detection, SHA-256 fingerprint, Polars column stats
│   │   ├── mapper_llm.py           # NVIDIA NIM structured outputs for cold-start & drift patches
│   │   ├── compiler.py             # Deterministic Polars expression compiler (zero LLM)
│   │   ├── drift_detector.py       # Structural (Jaccard) & semantic (null-spike) drift checks
│   │   ├── extractor.py            # PyMuPDF text/vision router + NVIDIA NIM invoice extraction
│   │   ├── reconciler.py           # Pure Python Decimal & SQL 3-way reconciliation rules
│   │   ├── llm_client.py           # NVIDIA NIM client (OpenAI-compatible, strict JSON-schema output)
│   │   ├── json_schema.py          # Strict JSON-schema generation for LLM structured output
│   │   ├── corrections.py          # Operator-resolve diffing / correction tagging
│   │   ├── po_status.py            # PO line status recomputation from approved quantities
│   │   └── routes/
│   │       ├── clients.py          # List/create clients (beyond the §7 contract)
│   │       ├── onboarding.py       # Upload ERP, preview spec, approve v1/v2, replay batch
│   │       ├── invoices.py         # Upload PDF, list queue, get signed URL, resolve overrides
│   │       └── metrics.py          # Ops KPIs (auto-approval %, batch latency, drift recoveries)
│   ├── scripts/
│   │   ├── generate_chaos.py       # Generates 5 dirty ERP formats (incl. semantic drift), 25 PDFs
│   │   └── run_benchmark.py        # End-to-end evaluation printing precision/recall & latency
│   ├── tests/
│   │   ├── test_compiler.py
│   │   ├── test_profiler.py
│   │   ├── test_json_schema.py
│   │   ├── test_corrections.py
│   │   ├── test_drift.py
│   │   └── test_reconciler.py
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── api/                    # Typed Fetch/Axios client for FastAPI endpoints
│   │   ├── components/
│   │   │   ├── MappingStudio.tsx   # Source-to-target column mapper + live 20-row preview
│   │   │   ├── DriftDiffModal.tsx  # Side-by-side v1 vs v2 schema diff & batch replay button
│   │   │   ├── InvoiceQueue.tsx    # Filterable queue with discrepancy badges
│   │   │   ├── InvoiceReviewer.tsx # Split-screen PDF iframe + editable form & error flags
│   │   │   └── OpsMetricsBar.tsx   # Live telemetry KPI cards
│   │   ├── App.tsx
│   │   ├── main.tsx
│   │   └── *.test.{ts,tsx}       # Vitest + Testing Library (npm test)
│   ├── package.json
│   └── src/index.css          # Tailwind CSS 4 (via @tailwindcss/vite; no tailwind.config.js)
├── ARCHITECTURE.md
└── README.md
```

---

## 6. Step-by-Step Implementation Guide

### Step 1: ERP File Ingestion & Statistical Profiling (`profiler.py` & `storage.py`)
**Goal:** Normalize `.csv`, `.xlsx`, and `.json` exports into tabular Polars DataFrames, persist raw bytes in Supabase Storage, and extract a lightweight statistical column profile.

* **Tools & APIs to Look Up:**
  * `supabase.storage.from_(bucket).upload(path, file_bytes)`
  * `polars.read_csv()`, `polars.read_excel()`, `polars.json_normalize()`
  * `hashlib.sha256`
* **Implementation Details:**
  1. **Raw Storage Persistence:** On `POST /onboarding/upload`, immediately upload raw file bytes to `erp-batches/{client_id}/{batch_id}_{filename}` so the original file is preserved for later replay if mapping approval or drift recovery is needed.
  2. **Smart Header Row Detection:** Legacy exports often contain 2–5 metadata title rows before the actual table header. Read the first 10 rows without headers (`has_header=False`), score each row by `(count of unique non-null string cells) / total_cols`, promote the highest-scoring row as the header, and slice off rows above it.
  3. **Deterministic Fingerprinting:** Normalize all column names (`col.strip().lower()`), sort them alphabetically, join with `|`, and compute the SHA-256 hex digest (`header_fingerprint`).
  4. **Column Profiler:** Never pass raw rows to an LLM. Compute a compact profile list where each entry has:
     * `column_name` (original string)
     * `inferred_dtype` (`"numeric_like"`, `"date_like"`, `"string"`, `"mixed"`)
     * `null_pct` (float `0.0`–`1.0`)
     * `unique_count` (int)
     * `sample_values` (up to 5 distinct non-null stringified examples, e.g., `["₹ 14,500.00", "Rs. 9,200"]`).

---

### Step 2: Declarative Transform DSL & AI Schema Mapping (`schemas.py` & `mapper_llm.py`)
**Goal:** Define a constrained transformation DSL in Pydantic and prompt NVIDIA NIM (`NIM_TEXT_MODEL`) to infer mappings from the column profile onto `canonical_purchase_orders`.

* **Tools & APIs to Look Up:**
  * `pydantic.BaseModel`, `typing.Literal`, `typing.Union` (Discriminated Unions)
  * `openai.AsyncOpenAI(base_url=NVIDIA_BASE_URL, api_key=NVIDIA_API_KEY)` (NVIDIA NIM, OpenAI-compatible), `chat.completions.create(..., response_format={"type": "json_schema", "json_schema": {"name": "MappingSpecDraft", "schema": …, "strict": True}})` via `llm_client.NIMClient.generate_structured()`
* **Implementation Details:**
  1. **Constrained Transform DSL:** Define an explicit set of safe operations your compiler can execute:
     * `{"op": "trim"}`
     * `{"op": "uppercase"}`
     * `{"op": "strip_currency"}` (strips `$`, `₹`, `€`, `Rs.`, `INR`, `USD`, whitespace)
     * `{"op": "remove_commas"}`
     * `{"op": "to_decimal"}`
     * `{"op": "multiply", "factor": float}` (e.g., `0.001` to convert grams to `KG`)
     * `{"op": "parse_date", "format": str}` (Python `strptime` format, e.g., `"%d-%b-%y"`)
  2. **LLM Prompting:** Pass *only* the target canonical schema description and the Step 1 JSON column profile to NVIDIA NIM. Instruct it to return a `MappingSpecDraft` mapping each canonical target column (`po_number`, `vendor_name`, `sku`, `ordered_qty`, `unit_of_measure`, `unit_price`, `currency`, `expected_delivery_date`) either to a `source_col` + ordered list of `transforms`, or to a static `constant_value` (e.g., `"INR"` when no currency column exists), plus a `confidence` score per field.
  3. **In-Memory Dry-Run Preview:** Immediately run the drafted spec through `compiler.py` on the first 20 rows of the uploaded file so the API returns both `draft_spec` and `preview_rows` + `coercion_warnings`.

---

### Step 3: Spec Compilation & Deterministic Execution (`compiler.py`)
**Goal:** Translate approved `MappingSpec` JSON rulebooks into vectorized Polars expressions that execute recurring batches without LLM calls.

* **Tools & APIs to Look Up:**
  * Polars expression chaining: `pl.col(src).str.strip_chars()`, `.str.replace_all()`, `.cast(pl.Decimal(12, 2), strict=False)`, `.str.to_date(fmt, strict=False)`
  * SQLAlchemy PostgreSQL upsert: `sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update(...)`
* **Implementation Details:**
  1. **Approval Endpoint (`POST /onboarding/specs/approve`):** Accepts the human-verified `MappingSpec` from the React UI, sets `is_active = False` on any previous spec for `(client_id, header_fingerprint)`, inserts the new spec with `version = prev_version + 1`, and triggers batch execution.
  2. **Expression Compiler:** Iterate through each target field in `spec_payload.column_mappings`, start with `expr = pl.col(source_col).cast(pl.Utf8)`, and fold each operation in `transforms` onto `expr`. Always use `strict=False` on numeric/date casts so dirty cells evaluate to `null` instead of throwing unhandled exceptions.
  3. **Validation & Upsert:** Separate rows where any required canonical field (`po_number`, `vendor_name`, `sku`, `ordered_qty`, `unit_price`) evaluated to `null` after coercion. Upsert clean rows into `canonical_purchase_orders` and record exact `rows_total`, `rows_loaded`, and `execution_ms` on `ingestion_batches`.

---

### Step 4: Schema Drift Detection & Self-Healing Patch Loop (`drift_detector.py`)
**Goal:** Automatically catch upstream schema mutations on recurring client uploads, quarantine the batch, and generate a `v2` patch diff.

* **Tools & APIs to Look Up:**
  * Set intersection/union for Jaccard similarity; `difflib.get_close_matches`
* **Implementation Details:**
  1. **Structural Drift Check (Pre-Execution):** If `(client_id, header_fingerprint)` has no exact active spec, query all active specs for that `client_id` and compute Jaccard similarity between the incoming header set and each spec's `source_columns`. If similarity is `>= 0.60`, classify it as **Structural Drift** (e.g., 1–2 columns renamed or added) rather than a brand-new client format.
  2. **Semantic / Coercion Drift Check (Post-Execution):** Even when headers match identically, inspect the post-compilation `null` rate of required fields. If any required field exhibits `> 5.0%` newly introduced `null` values (e.g., upstream date format changed from `YYYY-MM-DD` to `DD/MM/YYYY`), abort the DB upsert and classify as **Semantic Drift**.
  3. **Targeted Patch Generation:** Mark the batch `DRIFT_QUARANTINED` (raw file is already safely stored in Supabase Storage), populate `drift_report` (listing missing headers, new headers, or failing sample values), and pass `existing_spec + new_profile + drift_report` to NVIDIA NIM to output a patched `draft_spec`. Once approved via the UI diff modal, download the quarantined file from Supabase Storage and replay it automatically.

---

### Step 5: Multi-Layout PDF Invoice Extraction (`extractor.py`)
**Goal:** Deduplicate incoming vendor PDFs and extract structured header and line-item data using a hybrid text/vision router.

* **Tools & APIs to Look Up:**
  * `fitz` (`PyMuPDF`): `doc = fitz.open(stream=pdf_bytes, filetype="pdf")`, `page.get_text("text")`, `page.get_pixmap(dpi=200).tobytes("png")`
  * NVIDIA NIM multimodal `image_url` content parts (`data:image/png;base64,...`) sent to `NIM_VISION_MODEL` via `llm_client.NIMClient.extract_from_images()`
* **Implementation Details:**
  1. **Hash Idempotency:** Compute `sha256` of the raw PDF bytes on `POST /invoices/upload`. If `file_hash` exists in `invoices`, return the stored record without re-running extraction. Otherwise, upload bytes to `invoices/{file_hash}.pdf` in Supabase Storage.
  2. **Hybrid Text vs. Vision Router:** Extract text across all pages using `PyMuPDF`. If average selectable characters per page is `>= 150`, pass the extracted layout text to the NVIDIA NIM text model (`NIM_TEXT_MODEL`, `ExtractedInvoice` response schema). If `< 150` characters (scanned/image PDF), render each page at 200 DPI to PNG and pass the image parts to the NVIDIA NIM vision model (`NIM_VISION_MODEL`) so multimodal vision parses table columns accurately.

---

### Step 6: Deterministic 3-Way Invoice-to-PO Reconciliation (`reconciler.py`)
**Goal:** Audit extracted invoices against `canonical_purchase_orders` and historical `invoice_line_items` using pure Python `Decimal` math and SQL rules.

* **Tools & APIs to Look Up:**
  * `decimal.Decimal`, `decimal.ROUND_HALF_UP`
* **Implementation Details:**
  Implement independent rule functions returning `Discrepancy(code, severity, field_path, message, expected_value, actual_value)`:
  1. `LOW_CONFIDENCE` / `MISSING_REQUIRED_FIELD`: `extraction_confidence < 0.85` or null `vendor_name` / `invoice_number` / `total_amount`.
  2. `DUPLICATE_INVOICE`: Another invoice with the same normalized `(client_id, vendor_name, invoice_number)` already exists.
  3. `MATH_MISMATCH`: `abs((qty * unit_price) - line_total) > Decimal("0.05")`, `abs(sum(line_totals) - subtotal) > Decimal("0.05")`, or `abs((subtotal + tax_amount) - total_amount) > Decimal("0.05")`.
  4. `PO_NOT_FOUND` / `PO_CLOSED`: `po_number` does not exist in `canonical_purchase_orders` for that `client_id`, or `status == 'CLOSED'`.
  5. `UNKNOWN_SKU`: Extracted line-item `sku` does not match any row for that `po_number`.
  6. `PRICE_VARIANCE`: `(invoice_unit_price - po_unit_price) / po_unit_price > Decimal("0.02")` (`> 2%` over PO price).
  7. `QTY_OVERBILL`: `invoice_qty + sum(previously_approved_qty_for_po_sku) > po_ordered_qty` (accurately supports multi-invoice split shipments).
  * **Routing:** If `len(discrepancies) == 0`, set status to `AUTO_APPROVED`; otherwise set to `NEEDS_REVIEW`.

---

### Step 7: Operator Console & Chaos Benchmark (`frontend/` & `scripts/`)

#### 7.1 React Operator Console
1. **Mapping Studio (`MappingStudio.tsx`):**
   * Left column: Source headers with sample value tooltips and inferred data types.
   * Middle column: Target canonical field dropdowns + ordered transform rule chips (`strip_currency`, `multiply`, `parse_date`).
   * Bottom panel: Live 20-row preview table highlighting coerced values and any `null` failures before the operator clicks **Approve & Compile Spec**.
2. **Drift Diff & Replay Modal (`DriftDiffModal.tsx`):**
   * Triggered when clicking a `DRIFT_QUARANTINED` batch. Displays a side-by-side `v1 -> v2` diff highlighting renamed source columns or updated date/unit transforms, with an **Approve Patch & Replay Batch** button.
3. **Split-Screen Invoice Reviewer (`InvoiceReviewer.tsx`):**
   * Left pane: `<iframe src={invoice.signed_url} />` populated via a 1-hour Supabase Storage signed URL (`create_signed_url`).
   * Right pane: Red/amber discrepancy alert banners at the top + editable inputs for header and line-item fields (flagged fields highlighted). Submitting changes computes a field-level diff against `raw_extraction` and saves rows into `audit_corrections`.
4. **Ops Telemetry Bar (`OpsMetricsBar.tsx`):**
   * Live KPIs from `GET /metrics/summary`: *Invoice Auto-Approval Rate (%)*, *Median Compiled Batch Latency (ms)*, *Schema Drift Recoveries*, and *Field-Level Extraction Accuracy (%)* (computed from `audit_corrections`).

#### 7.2 Synthetic Chaos Benchmark (`scripts/generate_chaos.py` & `scripts/run_benchmark.py`)
Write two standalone CLI scripts to generate verifiable portfolio metrics:
* **`generate_chaos.py`:**
  * Creates 4 distinct client ERP exports:
    1. *Legacy CSV:* 3 junk title rows, Latin-1 encoding, Indian comma formatting (`1,45,000.00`), dates as `14-Nov-26`.
    2. *Abbreviated XLSX:* Cryptic headers (`EBELN`, `MATNR`, `MENGE`, `NETPR`), quantities in grams requiring `0.001` scaling to `KG`.
    3. *Nested JSON Export:* Nested order lines requiring `json_normalize`.
    4. *Month-2 Drift File:* Mutated version of Client 1 where `NET_RATE` is renamed to `UNIT_COST_INR` and 20% of dates shift format.
  * Generates 25 multi-template PDF invoices via `reportlab` (15 clean invoices that must auto-approve + 10 injected failures covering math errors, `+12%` price hikes, duplicate uploads, overbilled split shipments, and invalid POs).
* **`run_benchmark.py`:** Runs the full dataset through your FastAPI endpoints and prints a summary report of **Schema Mapping Accuracy**, **Drift Detection & Recovery Rate**, **Invoice Discrepancy Precision/Recall**, and **P50/P95 Deterministic Batch Execution Latency**.

---

## 7. API Contract Reference

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/onboarding/upload` | Upload ERP export (`.csv`, `.xlsx`, `.json`), fingerprint headers, execute active spec or return draft mapping / drift report |
| `POST` | `/onboarding/specs/preview` | Dry-run an edited `MappingSpecDraft` against the top 20 rows of a batch |
| `POST` | `/onboarding/specs/approve` | Persist approved `v1`/`v2` `MappingSpec`, deactivate older version, and execute/replay batch |
| `GET` | `/onboarding/batches` | List recent ingestion batches with status (`COMPLETED`, `PENDING_MAPPING`, `DRIFT_QUARANTINED`) |
| `POST` | `/invoices/upload` | Upload vendor PDF invoice, run hybrid extraction + 3-way reconciliation |
| `GET` | `/invoices` | List invoices filterable by status (`AUTO_APPROVED`, `NEEDS_REVIEW`, `APPROVED`) |
| `GET` | `/invoices/{id}` | Fetch invoice details, `discrepancies`, `raw_extraction`, and a 1-hour Supabase Storage `signed_url` |
| `POST` | `/invoices/{id}/resolve` | Submit human-corrected fields, log field diffs to `audit_corrections`, mark `APPROVED` or `REJECTED` |
| `GET` | `/metrics/summary` | Return aggregate operational KPIs (across all clients) for the dashboard telemetry bar |

Beyond this contract, the implementation also serves `GET /health`, `GET`/`POST /clients`, and `GET /onboarding/batches/{id}` (see `README.md` for the full current endpoint list).

---

## 8. Recommended Build Order
1. **Database & Storage Foundation:** Run `schema.sql` in Supabase SQL Editor, create the private `hermes-docs` bucket, and verify `db.py` + `storage.py` connections.
2. **Deterministic Core & Unit Tests:** Build `schemas.py`, `profiler.py`, `compiler.py`, `drift_detector.py`, and `reconciler.py` with `pytest` unit tests before wiring any LLM calls.
3. **NVIDIA NIM Integration:** Implement `mapper_llm.py` and `extractor.py` on `llm_client.NIMClient` (OpenAI-compatible API; `NIM_TEXT_MODEL` for text/mapping, `NIM_VISION_MODEL` for scanned PDFs) using strict JSON-schema structured outputs.
4. **FastAPI Routes & Chaos Benchmark:** Wire up `onboarding.py`, `invoices.py`, and `metrics.py`, then run `generate_chaos.py` + `run_benchmark.py` to validate end-to-end metrics.
5. **React Operator Console:** Build `MappingStudio`, `DriftDiffModal`, `InvoiceReviewer`, and `OpsMetricsBar` on top of the verified API.