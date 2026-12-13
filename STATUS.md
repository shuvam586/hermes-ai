# HermesRecon AI — Implementation Status

_Updated 2026-12-13. `pytest backend/tests`: **30 passed** on Python 3.12 and 3.14; `npm test` in `frontend/`: **42 passed**. The API has been run end to end against the live Supabase project and NVIDIA NIM, and the full chaos benchmark passed 25/25 invoices with 100% mapping, value, drift and discrepancy accuracy, on both the raw-SQL and the ORM routes (results in `README.md`)._

**Overall: SPEC §6–7 is complete, backend and React console, except where noted.**

Legend: ✅ Done · 🟡 Partial / deviates from spec · ❌ Not started

---

## Build Stages (SPEC §8)

| # | Stage | Status |
|---|---|---|
| 1 | Database & storage foundation | ✅ `schema.sql` (indexes + RLS), `models.py`, Alembic `0001`–`0002`; applied and verified on Supabase |
| 2 | Deterministic core and unit tests | ✅ 30 tests across 6 files |
| 3 | LLM integration | ✅ **NVIDIA NIM** (OpenAI-compatible, primary LLM provider); strict JSON-schema output |
| 4 | FastAPI routes and chaos benchmark | ✅ All endpoints verified live; 25-invoice benchmark |
| 5 | React operator console | ✅ All five spec components plus supporting components; type-checked, built, driven end to end in headless Edge, and unit-tested (42 Vitest tests) |

---

## Steps (SPEC §6)

### Step 1 — Ingestion & Profiling: ✅
- Raw file is stored first at `erp-batches/{client_id}/{batch_id}_{filename}`.
- CSV (UTF-8, falling back to Latin-1), XLSX, and JSON. Nested order lines become one row per line; nested objects get dotted names (`vendor.name`).
- Header-row detection over the first 10 rows, SHA-256 header fingerprint, and a column profile (dtype, null %, unique count, 5 samples).

### Step 2 — DSL & AI Mapping: ✅
- 7-op transform DSL (a single `TransformOp` model with optional `factor`/`format`, not a discriminated union).
- The LLM sees only the profile, never raw rows, and its output is checked against the real columns.
- Previews return `preview_rows` plus `coercion_warnings` (failed count, % and failing sample values per field).

### Step 3 — Compiler & Execution: ✅
- Polars expressions with `strict=False`. Numerics stay `pl.Decimal(38, 9)` and are rounded to the DB scale with Python `ROUND_HALF_UP` (Polars alone rounds half-to-even). Values too large for their NUMERIC column are invalid rows.
- Approve deactivates the old spec, inserts `version = max + 1`, executes, and upserts on `(client_id, po_number, sku)`.
- Connection handling: `pool_recycle=240`, and the DB connection is released (`release_connection`) before Storage/LLM calls, since the pooler path drops connections idle 5–7 min.

### Step 4 — Drift Detection & Self-Healing: ✅
- Structural: Jaccard ≥ 0.60 against the client's active specs, with missing/new columns and `difflib` `rename_candidates`.
- Semantic: > 5% *newly introduced* nulls (non-empty raw cells that failed coercion) in a required or date field; blank cells don't count. Reports the failing column and its failing values.
- Quarantined batches keep `drift_report` and `draft_spec`; approval replays the stored raw file.
- Spec versions count per `(client, fingerprint)`, so a structural patch is `v1` of the new header set rather than `v2` of the old one.

### Step 5 — PDF Extraction: ✅
- SHA-256 idempotency. An exact file already uploaded by a *different* client now returns 409 instead of leaking that client's invoice.
- Text path at ≥ 150 chars/page, otherwise 200 DPI PNG pages to the vision model (max 5 pages).
- Strict JSON schema (every field required, nullable where allowed). Without it the model omitted `line_items` and `po_number`, which is why all 12 invoices from earlier runs were stuck in `NEEDS_REVIEW`.
- LLM calls time out after 90 s (2 retries) instead of the SDK's 600 s.

### Step 6 — Reconciliation: ✅
- All 9 discrepancy codes, `Decimal` math, cumulative quantity across approved invoices.
- PO line status is recomputed from approved quantities (`OPEN` → `PARTIALLY_FULFILLED` → `CLOSED`) after an auto-approval, after any operator resolve (old and new PO, so rejecting an earlier approval reopens it), and after an ERP upsert. Invoices against a fully billed PO now get `PO_CLOSED`.

### Step 7.1 — React Operator Console: ✅
- `frontend/`: Vite + React 19 + TypeScript + Tailwind 4 + Lucide, with a typed API client and a dev proxy from `/api` to :8000.
- **MappingStudio:** source columns (type, null %, samples, which fields use each), per-field source/constant and an ordered transform chain with parameters, LLM confidence dots, and a live 20-row preview with coercion warnings and invalid rows.
- **DriftDiffModal:** drift summary (missing/new columns, rename hints, failing values), side-by-side v1 → patch diff, patched preview, *Approve Patch & Replay Batch*, or *Edit in Mapping Studio*.
- **InvoiceQueue:** status filters and discrepancy badges. **InvoiceReviewer:** signed-URL PDF iframe beside editable fields, error banners, flagged fields, live arithmetic checks, per-field "error is on the document" toggle, approve/reject.
- **OpsMetricsBar:** the four spec KPIs, polled every 10 s.
- Frontend unit tests: 42 Vitest + Testing Library tests (`npm test` in `frontend/`). Not covered: authentication.

### Step 7.2 — Chaos Benchmark: ✅
- `generate_chaos.py`: 5 ERP files (legacy CSV, SAP XLSX in grams, nested JSON, month-2 structural drift, month-3 semantic drift) and 25 invoices (15 clean, 10 failures) in 3 layouts, 3 scanned.
- `run_benchmark.py`: mapping accuracy vs ground truth, loaded-value accuracy, drift detection/recovery, status and per-code precision/recall, hash idempotency, P50/P95 for compile-only, full request and invoice processing.
- Each run stamps PDFs with a run ID, because the file-hash dedupe is global and repeated runs used to return stale invoices. Each run's `BENCH_*` client is deleted (rows + storage files) at the end of the run unless `--keep-client` is passed.

---

## API (SPEC §7)

All 9 endpoints plus `/health` are implemented on the ORM (`metrics.py` stays SQL for its aggregates) and were exercised live. Beyond the SPEC §7 contract, the console is served by `GET`/`POST`/`DELETE /clients` (delete cascades to the client's rows and removes its storage files), `GET /onboarding/batches/{id}`, the file profile + invalid rows returned by spec preview, and the `?client_id=` filter on the invoice list (full current list in `README.md`).

| Endpoint | Note |
|---|---|
| `POST /invoices/{id}/resolve` | Diffs header and line-item fields; replaces stored line items; `document_error_fields` marks fixes to errors on the document itself |
| `GET /metrics/summary` | Aggregates across **all** clients (not client-scoped). Batch P50/P95 from stored `compile_ms` (request time reported separately); extraction accuracy counts only `EXTRACTION_ERROR` corrections |

---

## Deviations from SPEC
- `.env` uses `SUPABASE_SERVICE_ROLE_KEY` and `NVIDIA_*` keys; see `.env.example`.
- Both DB URLs may be bare `postgresql://`; the app pins asyncpg, Alembic pins psycopg.

## Next Steps
Remaining work is tracked in `TODO.md` only: validate on real exports, a regression suite from `audit_corrections`, an async worker queue, and fuzzy SKU resolution.
