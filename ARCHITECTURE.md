# Architecture & Design Decisions — HermesRecon AI

## 1. Design Philosophy: Hybrid Deterministic + Probabilistic Engineering

A common failure mode in enterprise AI prototypes is asking an LLM to act as both a parser and a business-rule engine—leading to silent arithmetic hallucinations, high per-row inference costs, and non-reproducible pipelines.

**HermesRecon AI** enforces a strict architectural boundary between **probabilistic inference** and **deterministic execution**:

1. **LLMs are only used for structural ambiguity:**
   * Inferring schema mappings and data-cleaning rules from compact statistical column profiles (cold start or schema drift).
   * Extracting structured fields from unstructured, multi-template vendor PDFs.
2. **Code and SQL own every state transition, calculation, and policy check:**
   * Recurring ERP batches execute through compiled, vectorized **Polars** expressions with **zero LLM calls**.
   * All financial math uses Python `decimal.Decimal` (`ROUND_HALF_UP`) and PostgreSQL `NUMERIC` types.
   * All 3-way matching rules (duplicate detection, PO status, price variance, split-shipment quantity limits) run as pure deterministic checks.

---

### 1.1 LLM Provider
The project's primary LLM provider is **NVIDIA NIM**, accessed through its OpenAI-compatible API (`backend/app/llm_client.py`, `openai` SDK). Text extraction and schema mapping use `NIM_TEXT_MODEL`; scanned invoices use `NIM_VISION_MODEL`. Every call requests strict `json_schema` structured output built by `json_schema.strict_json_schema()`, which marks every field required (nullable where allowed) so the model cannot silently omit `line_items` or `po_number`. Only `llm_client.py` talks to the provider, so swapping providers touches one file.

## 2. System Topology

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                         React + TypeScript Operator Console                  │
│   ┌────────────────────┐   ┌─────────────────────┐   ┌───────────────────┐   │
│   │   Mapping Studio   │   │   Drift Diff Modal  │   │ Split-Screen PDF  │   │
│   │  (v1 Spec Builder) │   │ (v1 -> v2 Recovery) │   │ Invoice Reviewer  │   │
│   └─────────┬──────────┘   └──────────┬──────────┘   └─────────┬─────────┘   │
└─────────────┼─────────────────────────┼────────────────────────┼─────────────┘
              │ REST / JSON             │                        │
              ▼                         ▼                        ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                            FastAPI Application Layer                         │
│                                                                              │
│  ┌────────────────────────────────────┐  ┌────────────────────────────────┐  │
│  │       ERP Onboarding Pipeline      │  │   Invoice Audit Pipeline       │  │
│  │                                    │  │                                │  │
│  │  1. Header Scanner & Fingerprint   │  │  1. SHA-256 Hash Idempotency   │  │
│  │  2. Polars Statistical Profiler    │  │  2. Hybrid Text/Vision Router  │  │
│  │  3. LLM DSL Mapper (Cold/Drift)    │  │  3. LLM Structured Output      │  │
│  │  4. Polars Expression Compiler     │  │  4. Decimal + SQL Reconciler   │  │
│  │  5. Two-Tier Drift Detector        │  │  5. Diff-Tracking Audit Logger │  │
│  └─────────────────┬──────────────────┘  └───────────────┬────────────────┘  │
└────────────────────┼─────────────────────────────────────┼───────────────────┘
                     │                                     │
         ┌───────────┴───────────┐             ┌───────────┴───────────┐
         ▼                       ▼             ▼                       ▼
┌──────────────────┐   ┌─────────────────────────────────┐   ┌──────────────────┐
│  NVIDIA NIM API  │   │      Supabase PostgreSQL        │   │ Supabase Storage │
│  (Structured     │   │                                 │   │ (`hermes-docs`)  │
│   JSON Outputs)  │   │  • mapping_specs (JSONB DSL)    │   │                  │
│                  │   │  • ingestion_batches            │   │  • erp-batches/  │
│  • Schema Mapper │   │  • canonical_purchase_orders    │   │  • invoices/     │
│  • PDF Extractor │   │  • invoices & line_items        │   │  (Signed URLs)   │
│                  │   │  • audit_corrections            │   │                  │
└──────────────────┘   └─────────────────────────────────┘   └──────────────────┘
```

---

## 3. Core Subsystem Deep Dive

### 3.1 Statistical Column Profiler (`profiler.py`)
Passing raw client spreadsheets into an LLM context window fails on large files (token limits, high latency, privacy exposure). Instead, `profiler.py` reduces an arbitrary $N$-row file into a fixed-size statistical summary (~500–800 tokens):

* **Header Row Discovery:** Legacy ERP exports frequently prepend report titles, export timestamps, or blank lines before the table header. The scanner inspects rows `0..9`, scoring each row by non-null unique string density, and promotes the highest-scoring row before slicing data rows.
* **Schema Fingerprinting:** All detected headers are trimmed, lowercased, sorted lexicographically, joined with `|`, and hashed via `SHA-256`. This fingerprint acts as a deterministic cache key in `mapping_specs`.
* **Column Summary:** For each column, Polars computes `inferred_dtype`, `null_pct`, `unique_count`, and up to 5 stratified non-null sample values.

### 3.2 Constrained Transformation DSL & Compiler (`schemas.py` & `compiler.py`)
Rather than allowing an LLM to generate arbitrary Python code (`eval`/`exec` security risk and syntax fragility), the LLM outputs a declarative JSON rulebook constrained by a single Pydantic `TransformOp` model (one `op` name with optional `factor`/`format`, not a discriminated union):

```json
{
  "po_number": { "source_col": "EBELN", "transforms": [{ "op": "trim" }, { "op": "uppercase" }] },
  "ordered_qty": {
    "source_col": "MENGE_GRAMS",
    "transforms": [{ "op": "to_decimal" }, { "op": "multiply", "factor": 0.001 }]
  },
  "unit_price": {
    "source_col": "NETPR",
    "transforms": [{ "op": "strip_currency" }, { "op": "remove_commas" }, { "op": "to_decimal" }]
  },
  "expected_delivery_date": {
    "source_col": "EINDT",
    "transforms": [{ "op": "parse_date", "format": "%d-%b-%y" }]
  }
}
```

* **Vectorized Execution:** `compiler.py` folds each transform list into a native Polars `Expr` chain.
* **Non-Crashing Coercion (`strict=False`):** All numeric and date casts run with `strict=False`. Malformed cells become `null` rather than raising runtime exceptions, allowing the pipeline to quantify exact row-level failure rates and isolate bad records without halting clean rows.

### 3.3 Two-Tier Schema Drift Detector (`drift_detector.py`)
Upstream client exports evolve silently. HermesRecon AI guards against both structural and semantic mutations:

1. **Structural Drift (Pre-Execution):**
   * Triggered when `(client_id, header_fingerprint)` misses in `mapping_specs`, but the incoming header set has **Jaccard similarity $\ge 0.60$** against an active spec for that client (e.g., 1–2 columns were renamed or added).
   * Instead of treating the file as an unknown cold-start schema, the system passes the existing `v1` `MappingSpec` plus the new column profile to the LLM to synthesize a targeted `v2` patch.
2. **Semantic / Coercion Drift (Post-Execution):**
   * Triggered when headers match `v1` identically, but executing the compiled Polars expressions causes **$> 5.0\%$ newly introduced `null` values** in required target columns (e.g., an upstream ERP update silently changes date formatting from `YYYY-MM-DD` to `DD/MM/YYYY`).
   * The database upsert is aborted before corrupting `canonical_purchase_orders`, the batch is marked `DRIFT_QUARANTINED`, and the raw file—already persisted in Supabase Storage—is queued for `v2` patch approval and replay.

### 3.4 Hybrid PDF Extraction Router (`extractor.py`)
Vendor invoices arrive as both native digital PDFs and scanned image PDFs:

* **Idempotency Gate:** Incoming PDF bytes are hashed (`SHA-256`) before any storage or LLM call. Duplicate uploads immediately return the existing invoice record.
* **Density-Based Routing:** `PyMuPDF` (`fitz`) extracts text across all pages.
  * If average selectable characters per page is **$\ge 150$**, layout-preserved text is sent to the text model (lower latency and token cost).
  * If **$< 150$** characters (scanned or image-only PDF), pages are rendered at `200 DPI` to PNG and passed via multimodal vision inputs so table boundaries and multi-column alignments remain intact.

### 3.5 Deterministic 3-Way Reconciliation (`reconciler.py`)
Extracted invoices are validated against `canonical_purchase_orders` and historical `invoice_line_items`:

* **Precision Arithmetic:** All monetary values use `Decimal` quantized to `0.01` (`ROUND_HALF_UP`).
* **Split-Shipment Awareness:** Rather than comparing a single invoice's quantity directly against `ordered_qty`, the reconciler queries the sum of previously approved quantities for `(client_id, po_number, sku)` plus the current invoice's billed quantity, catching cumulative overbilling across partial deliveries.
* **Closed-Loop Eval Dataset:** Whenever an operator overrides a flagged field in the split-screen UI, the backend diffs the submitted payload against `raw_extraction` and writes field-level records to `audit_corrections`, continuously tracking real-world extraction accuracy.

---

## 4. Failure Modes & Production Guardrails

| Failure Mode | Potential Impact | Guardrail Implemented |
| :--- | :--- | :--- |
| **Upstream ERP Column Rename** | Silent `KeyError` or null data ingestion | Jaccard header similarity check quarantines batch (`DRIFT_QUARANTINED`) and drafts a `v2` mapping diff |
| **Silent Date / Currency Format Shift** | Corrupted `null` prices or dates in canonical DB | `strict=False` coercion + `> 5%` null-spike threshold aborts upsert before writing |
| **LLM Hallucinated Arithmetic** | Approving an invoice whose line items don't sum to total | Pure Python `Decimal` verification flags `MATH_MISMATCH` (`> ±0.05`) regardless of LLM output |
| **Duplicate Invoice Re-Submission** | Double-paying the same vendor invoice | Two-layer check: `SHA-256` file hash deduplication + `(client_id, vendor_name, invoice_number)` business key check |
| **Split-Shipment Overbilling** | Vendor bills 100% of a PO twice across two separate invoices | SQL aggregation of historical approved line items enforces `cumulative_billed <= ordered_qty` |
| **PgBouncer Prepared Statement Collision** | `DuplicatePreparedStatementError` on Supabase transaction pooler | Session pooler (`port 5432`) for persistent FastAPI workers; `statement_cache_size=0` option documented for serverless |
| **Unauthorized PDF Bucket Access** | Exposure of sensitive vendor invoices | Private Supabase Storage bucket (`hermes-docs`) accessed only via short-lived (`3600s`) signed URLs |

---

## 5. Scalability & Production Evolution Path

While scoped cleanly as a modular monolith for rapid deployment and evaluation, the architecture separates concerns so individual bottlenecks can scale independently:

1. **Async Worker Queue:** Moving Polars batch execution and multimodal PDF extraction behind a task queue (e.g., Celery / ARQ + Redis) decouples HTTP upload latency from multi-page vision inference.
2. **Fuzzy Entity & SKU Resolution:** Adding `pgvector` embeddings on `canonical_purchase_orders(description, sku)` enables semantic fallback matching when vendor invoices use slightly different part descriptions than internal ERP SKUs.
3. **Automated Regression Testing from `audit_corrections`:** Periodically exporting rows from `audit_corrections` into a golden test suite allows prompt or model upgrades to be benchmarked against real historical edge cases before rollout.