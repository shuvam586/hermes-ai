# HermesRecon AI

Adaptive ERP onboarding and 3-way invoice reconciliation. An LLM drafts schema mappings and reads vendor PDFs; everything after that (recurring batch execution, drift checks, arithmetic and PO matching) is deterministic Python and SQL.

- **Onboarding:** profile any CSV, XLSX or JSON PO export, let the LLM draft a mapping in a constrained transform DSL, approve it, and every later batch with the same headers runs through compiled Polars expressions with no LLM call.
- **Drift self-healing:** renamed columns (structural drift) and silent format changes (semantic drift) quarantine the batch, and the LLM drafts a patched spec for one-click approval and replay.
- **Invoice reconciliation:** PDFs are deduplicated by SHA-256, read through a text or vision path, and checked against canonical POs with `Decimal` math: line and total arithmetic, duplicates, unknown PO or SKU, closed POs, >2% price variance and cumulative over-billing across split shipments.

See `ARCHITECTURE.md` for design decisions and `SPEC.md` for the original specification. `STATUS.md` tracks what is built.

## Stack

FastAPI, Pydantic v2, Polars, SQLAlchemy 2 (async, asyncpg), Alembic, Supabase Postgres + Storage, NVIDIA NIM (OpenAI-compatible API) for the LLM, PyMuPDF, reportlab. Operator console: React 19, TypeScript, Vite, Tailwind CSS 4, Lucide icons.

## Setup

Requires Python 3.11+ (tested on 3.12 and 3.14).

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; use .venv/bin/activate elsewhere
pip install -r backend/requirements.txt
cp .env.example .env              # then fill in the values
```

In Supabase:

1. Create a **private** Storage bucket named `hermes-docs`.
2. Create the schema, either way (both are idempotent):
   ```bash
   alembic -c backend/alembic.ini upgrade head
   ```
   or paste `backend/schema.sql` into the SQL editor (then `alembic -c backend/alembic.ini stamp head` if you want to use migrations later). Row-level security is enabled on every table with no policies, so client keys can read nothing; all traffic goes through the API, which connects as `postgres`.

Run everything from the repo root, where `.env` lives.

## Run

```bash
uvicorn backend.app.main:app --port 8000
```

`GET /health` checks Postgres, the bucket and both NIM models. Interactive docs are at `/docs`.

Operator console (needs Node 20+; proxies `/api` to the API on :8000):

```bash
cd frontend
npm install
npm run dev                       # http://localhost:5173
```

- **ERP onboarding:** upload exports and see every batch. A new format opens **Mapping Studio**: source columns with types and samples, per-field source or constant with an ordered transform chain, LLM confidence dots, and a live 20-row preview that flags values failing to convert. A drifted batch opens the **drift diff**: missing and new columns, rename hints, failing values, a v1 → patch comparison, and *Approve Patch & Replay Batch*.
- **Invoices:** a filterable queue with discrepancy badges, and a split-screen **reviewer**: the PDF from a signed URL beside editable header and line-item fields, error banners, flagged fields highlighted, live arithmetic checks, and an "error is on the document" toggle per corrected field.
- **Metrics bar:** auto-approval rate, compiled batch latency, drift recoveries and extraction accuracy, refreshed every 10 s.

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/onboarding/upload` | Upload an ERP export; runs the active spec, or returns a draft mapping or drift report |
| `GET` / `POST` | `/clients` | List clients / create one (`name`, `code`) |
| `DELETE` | `/clients/{id}` | Delete a client, all its data (FK cascade) and its storage files |
| `POST` | `/onboarding/specs/preview` | Dry-run an edited spec on the first 20 rows: valid and invalid rows, `coercion_warnings`, file profile |
| `POST` | `/onboarding/specs/approve` | Save a new spec version, deactivate the old one, execute or replay the batch |
| `GET` | `/onboarding/batches` | Recent ingestion batches (`?client_id=`) |
| `GET` | `/onboarding/batches/{id}` | One batch plus the spec it drifted from |
| `POST` | `/invoices/upload` | Upload a PDF invoice: extract, then reconcile |
| `GET` | `/invoices` | List invoices, optionally `?client_id=` and `?status=` |
| `GET` | `/invoices/{id}` | Invoice detail, line items and a 1-hour signed PDF URL |
| `POST` | `/invoices/{id}/resolve` | Operator decision with corrections; field diffs go to `audit_corrections`, tagged `DOCUMENT_ERROR` for paths listed in `document_error_fields`, else `EXTRACTION_ERROR`; PO status is refreshed |
| `GET` | `/metrics/summary` | Auto-approval rate, compiled batch latency P50/P95, drift recoveries, extraction accuracy (misreads only) — aggregated across all clients |

## Tests and benchmark

```bash
pytest backend/tests                              # backend unit tests, no network needed
cd frontend && npm test                           # frontend unit/component tests (Vitest)
python -m backend.scripts.generate_chaos          # 5 ERP files + 25 invoice PDFs + ground truth
python -m backend.scripts.run_benchmark           # needs the API running on :8000
```

The chaos set holds three dirty ERP formats (Latin-1 CSV with title rows and lakh-grouped prices, SAP-style XLSX in grams, nested JSON order lines), a month-2 file with a renamed column and mixed date formats (structural drift), a month-3 file with every date switched to ISO (semantic drift), and 25 invoices in three layouts, 3 of them scanned images: 15 clean and 10 injected failures. The benchmark scores mapping accuracy, loaded-value accuracy, drift detection and recovery, discrepancy precision and recall per status and per code, hash idempotency, and P50/P95 latency. It writes `backend/scripts/benchmark_report.json`. Each run uses a fresh client, so runs don't interfere, and deletes it afterwards (`--keep-client` keeps it for inspection).

### Latest results

Three full runs on 2026-12-13 against Supabase (ap-south-1) and NVIDIA NIM, from a Windows laptop. All scored identically on accuracy:

| Metric | Result |
| :--- | :--- |
| Schema mapping accuracy (LLM draft vs ground truth) | 100% (25/25 fields) |
| Loaded canonical value accuracy (qty, price, date) | 100% (51/51 cells) |
| Drift detection / recovery (structural + semantic) | 100% / 100% (2/2) |
| Invoice discrepancy precision / recall | 100% / 100% (TP 10, FP 0, FN 0, TN 15) |
| Failure-code precision / recall | 100% / 100% |
| Exact invoice matches (status and codes) | 25/25, including 3 scanned via vision |
| SHA-256 re-upload idempotency | Pass |
| PO line status after the run (`OPEN` / `PARTIALLY_FULFILLED` / `CLOSED`) | 17/17 |
| Resolve as document error (tagged `DOCUMENT_ERROR`, PO re-billed) | Pass |
| Compiled batch P50 / P95 (profile + Polars, 21 runs) | 8.8 / 11.3 ms to 21 / 32 ms; one run with other load on the machine: 39 / 295 ms |
| Repeat-upload request P50 / P95 (incl. storage + DB) | 773–864 / 1023–1195 ms |
| Invoice processing P50 / P95 | 3.5–3.7 s / 19–34 s (P95 is the vision path) |

The dataset is small and synthetic, and LLM output is not deterministic, so treat these numbers as a regression baseline, not as a measure of accuracy on real exports.

## Layout

```text
backend/
  app/            FastAPI app: profiler, compiler, drift_detector, mapper_llm, extractor,
                  reconciler, corrections, models, routes/
  migrations/     Alembic (baseline revision applies schema.sql)
  scripts/        generate_chaos.py, run_benchmark.py, chaos_data/
  tests/          pytest unit tests
  schema.sql      Source-of-truth DDL with indexes and RLS
frontend/
  src/api/        Typed client and response types
  src/components/ MappingStudio, DriftDiffModal, InvoiceQueue, InvoiceReviewer, OpsMetricsBar, ...
  src/lib/        Formatting and mapping-spec helpers
```
