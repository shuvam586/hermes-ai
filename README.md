# Hermes AI

[![CI](https://github.com/shuvam586/hermes-recon-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/shuvam586/hermes-recon-ai/actions/workflows/ci.yml)

Onboards purchase-order exports from any ERP and reconciles vendor invoices against them (3-way match), the way a forward-deployed engineer would set it up at a new customer.

**The core idea: the LLM drafts, code decides.** An LLM drafts the column mapping for a new export format and reads the fields off invoice PDFs. Everything after that is deterministic Python and SQL: the approved mapping is compiled to Polars and runs every later file with no LLM call, and every approve/reject decision is made by checks you can read and test.

## Results

Full end-to-end benchmark against the live stack (Supabase + Google Gemini), 2026-12-19, on a synthetic "chaos" dataset: 3 messy ERP formats, 2 drifted files and 26 invoices, 11 of them with planted errors and 3 scanned. Every upload went through the queue and the arq worker.

| What's measured | Result |
| :--- | :--- |
| LLM mapping drafts vs ground truth | 25/25 fields |
| Values loaded into Postgres (qty, price, date, unit) | 68/68 cells |
| Format drift caught and recovered (renamed column, changed date format) | 2/2 |
| Invoice errors flagged: precision / recall | 100% / 100% (11 caught, 0 false alarms) |
| Invoices with exactly the right status and error codes | 26/26, scans included |
| PO line status after all invoices (`OPEN` / `PARTIALLY_FULFILLED` / `CLOSED`) | 17/17 |
| Repeat file through the compiled mapping (profile + Polars) | 18 ms P50, 26 ms P95 |
| Invoice processing in the worker | 2.2 s P50, 2.9 s P95 |

The same benchmark also scored 100% on NVIDIA NIM in three earlier runs (2026-12-13, on the 25 invoices it had then). The dataset is small and synthetic, so treat these as a regression baseline rather than real-world accuracy.

**Scope:** a local tool for one operator onboarding a customer. There is no login or deployment packaging by design; every route is open, and CORS allows only the local console.

## What's in it

- **Onboarding without per-customer code.** A new CSV, XLSX or JSON export is profiled, and the LLM drafts a mapping in a small transform language (`trim`, `strip_currency`, `to_decimal`, `multiply`, `parse_date`, ...). An engineer reviews it in Mapping Studio with a live preview, approves it, and from then on files with those headers run through the compiled mapping in milliseconds.
- **Drift handling.** A renamed column, or a silent format change such as dates switching from `10-Jan-27` to `2027-01-10`, quarantines the batch. The LLM drafts a patch, and the engineer approves it and replays the file. Approval is refused if the next upload would be flagged again.
- **Invoice checks in exact `Decimal` arithmetic.** Line and total arithmetic, duplicates, unknown PO or SKU, closed POs, vendor and currency mismatch, price over the PO by more than 2%, and over-billing across split shipments. Checks for one PO take a Postgres advisory lock, so two invoices processed at once can't jointly over-bill it.
- **Reading PDFs.** Text PDFs go to the text model and scans to a vision model. If the vision provider is down, the pages are read with local OCR (RapidOCR) instead, and the reviewer is told.
- **Provider-agnostic LLM layer.** Google Gemini (default) or NVIDIA NIM behind one client (`LLM_PROVIDER`), both benchmarked. A provider outage is a config change.
- **Corrections are logged.** When a reviewer edits an invoice, every changed field is written to `audit_corrections`, tagged as a misread (`EXTRACTION_ERROR`) or an error on the document itself (`DOCUMENT_ERROR`); the metrics bar turns that into field-level extraction accuracy.
- **Worker queue.** Uploads return at once (`202 QUEUED`) and an arq worker on Redis does the processing. Failures are recorded on the row, and a failed invoice is processed again on re-upload.
- **Operator console.** React app with Mapping Studio, a drift diff view, an invoice queue, a side-by-side PDF reviewer with editable fields, and a live metrics bar, in light and dark mode.

## How it works

```text
ERP export ──► profile ──► known headers? ──yes──► compiled Polars mapping ──► drift check ──► canonical_purchase_orders
                                │ no                                              │ drift
                                ▼                                                 ▼
                       LLM drafts mapping ──► engineer approves ◄────── LLM drafts patch

Invoice PDF ──► SHA-256 dedup ──► text / vision / OCR extraction ──► reconciler (Decimal checks, PO lock)
                                                                       ├─► AUTO_APPROVED ──► PO status updated
                                                                       └─► NEEDS_REVIEW  ──► reviewer ──► audit_corrections
```

Both pipelines run in the worker: the upload route stores the file in Supabase Storage, creates the row as `QUEUED` and enqueues a job; the console polls the row until it leaves `QUEUED` / `PROCESSING`.

### Design notes

- **Profiles, not files, go to the LLM.** The profiler finds the real header row among the first 10 (legacy exports put report titles above it), fingerprints the headers (trimmed, lowercased, sorted, SHA-256) and reduces each column to its inferred type, null rate, distinct count and a few samples, including one of each value shape, so a rare second date format is visible. The fingerprint is the cache key for `mapping_specs`.
- **A DSL instead of generated code.** The LLM returns a JSON spec of whitelisted operations, never Python. Each mapping compiles to one Polars expression. Every step first brings its input to the type it works on, and casts are `strict=False`, so a bad cell becomes null instead of an exception. Those nulls are counted and shown as coercion warnings.
- **Exact numbers.** Polars works at `Decimal(38, 9)`. The final rounding to the database scale happens in Python with `ROUND_HALF_UP`, because Polars rounds half-to-even. Postgres stores `NUMERIC`, and the reconciler uses `Decimal` throughout.
- **Two drift checks.** *Structural:* the fingerprint misses, but the headers have Jaccard similarity ≥ 0.60 with an active spec. The LLM patches that spec rather than starting over, with difflib rename hints. *Semantic:* the headers match, but the spec now fails to convert more than 5% of a monitored field's non-empty values. The upsert is skipped, and the batch is quarantined with the failing samples.
- **Over-billing across invoices.** Quantity checks sum what earlier approved invoices billed for the same PO line. A `pg_advisory_xact_lock` per (client, PO) serialises the checks, so two concurrent invoices can't each miss the other.
- **Guardrails.** Duplicate invoices are caught by file hash and by (vendor, invoice number). PDFs live in a private bucket behind 1-hour signed URLs. Row-level security is on with no policies, so only the API (as the `postgres` role) can read the data.

## Stack

FastAPI, Pydantic v2, Polars, SQLAlchemy 2 (async), Supabase Postgres + Storage, Google Gemini or NVIDIA NIM through the OpenAI SDK, PyMuPDF, RapidOCR, arq + Redis. Console: React 19, TypeScript, Vite, Tailwind CSS 4. CI: GitHub Actions.

## Quick start

Needs Python 3.11+, Node 20+, Redis, a Supabase project and a Gemini API key (free from Google AI Studio).

```bash
python -m venv .venv
.venv/Scripts/activate                       # Windows; .venv/bin/activate elsewhere
pip install -r backend/requirements.txt
cp .env.example .env                         # fill in Supabase and GEMINI_API_KEY
```

In Supabase, create a **private** Storage bucket named `hermes-docs`, then paste `backend/schema.sql` into the SQL editor and run it. The file is idempotent: re-running it on an existing database is safe and adds anything an older database is missing.

Run the API, the worker and the console (from the repo root, where `.env` lives):

```bash
uvicorn backend.app.main:app --port 8000     # /health checks every dependency, /docs has the API
arq backend.app.worker.WorkerSettings        # processes queued uploads
cd frontend && npm install && npm run dev    # http://localhost:5173
```

On Windows, Memurai (`winget install Memurai.MemuraiDeveloper`, as administrator) provides Redis on port 6379. Use `redis://127.0.0.1:6379`, not `localhost`, which tries IPv6 first and times out arq's connection.

## Tests and benchmark

```bash
pytest backend/tests                         # unit tests, no network; test_api.py also runs if TEST_DATABASE_URL is set
cd frontend && npm test                      # frontend tests
python -m backend.scripts.generate_chaos     # build the benchmark dataset
python -m backend.scripts.run_benchmark      # full run against the API on :8000 and the worker (--keep-client to inspect)
```

`test_api.py` drives the real app and worker jobs against a throwaway schema in any Postgres 13+, with Storage and the LLM faked. CI runs it against a Postgres container, along with the unit tests, the type check and the frontend build, on every push.

## Configuration

Everything is in `.env` (see `.env.example`). The ones worth knowing:

| Setting | Default | What it does |
| :--- | :--- | :--- |
| `LLM_PROVIDER` | `gemini` | `gemini` or `nim`; only that provider's key is required |
| `REDIS_URL` | `redis://127.0.0.1:6379` | the arq queue shared by the API and the worker |
| `OCR_FALLBACK` | `true` | read scans with local OCR when the vision model is unavailable |
| `LLM_MAX_RETRIES` | 6 Gemini, 2 NIM | SDK retries per call; Gemini's free tier rate-limits bursts |
| `MAX_UPLOAD_MB` | `25` | upload size cap |

## API

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` / `POST` / `DELETE` | `/clients`, `/clients/{id}` | List, create, delete a client (with all its data and files) |
| `POST` | `/onboarding/upload` | Upload an ERP export; `202 QUEUED`. The worker runs the known mapping, or drafts a mapping or a drift patch |
| `POST` | `/onboarding/specs/preview` | Dry-run a mapping on the first 20 rows |
| `POST` | `/onboarding/specs/approve` | Save the mapping as a new version and load the whole file |
| `GET` | `/onboarding/batches`, `/onboarding/batches/{id}` | Batch history and detail (poll this after an upload) |
| `POST` | `/invoices/upload` | Upload a PDF; `202 QUEUED`, or the existing invoice for an exact duplicate |
| `GET` | `/invoices`, `/invoices/{id}` | Invoice queue and detail (with a 1-hour signed PDF URL; poll this after an upload) |
| `POST` | `/invoices/{id}/resolve` | Reviewer decision; corrections are logged, PO status refreshed |
| `GET` | `/metrics/summary` | Auto-approval rate, compiled latency, drift recoveries, extraction accuracy |
| `GET` | `/health` | Postgres, Storage, LLM models and Redis, each reported separately |

If Redis is down, an upload answers `503` and its row is marked `FAILED`.

## Layout

```text
backend/app/
  main.py         FastAPI app, CORS, /health and every endpoint
  config.py       .env settings, async SQLAlchemy session, Supabase Storage
  models.py       SQLAlchemy tables + Pydantic DSL, extraction and request models
  llm.py          Gemini / NIM client, mapping and drift-patch prompts, PDF text/vision/OCR extraction
  erp.py          header profiling, Polars DSL compiler, structural and semantic drift
  reconciler.py   Decimal 3-way match, PO status refresh, correction diffs
  worker.py       arq queue and jobs: process_erp_batch, process_invoice
backend/schema.sql  the whole database schema (idempotent)
backend/scripts/    generate_chaos, run_benchmark
backend/tests/      test_erp, test_llm, test_reconciler, test_worker, test_api
frontend/src/       React console: api.ts (typed client), components/, lib/
```
