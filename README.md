# Hermes AI

[![CI](https://github.com/shuvam586/hermes-recon-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/shuvam586/hermes-recon-ai/actions/workflows/ci.yml)

An ERP-agnostic purchase-order and invoice reconciliation system that transforms unfamiliar ERP exports and invoice PDFs into a structured, auditable 3-way matching pipeline. Hermes uses LLMs for schema mapping and invoice extraction, with Redis-backed asynchronous workers coordinating ingestion, document processing, and reconciliation across purchase orders, invoices, and goods receipts.

The system follows a simple principle: LLMs handle ambiguity, deterministic code handles decisions. AI-assisted schema mapping and invoice extraction feed into a deterministic reconciliation engine built with Python, SQL, and Polars. Once mappings are approved, processing requires no further LLM calls, while every matching decision is backed by explicit, auditable validation rules.

<p align="center">
  <img src="./docs/demo.gif" alt="Demo GIF">
</p>

---

## Benchmark Highlights

Evaluated end-to-end through the FastAPI upload endpoints, Redis/arq worker queue, and live Postgres + LLM stack across messy multi-ERP exports, schema drift files, and standard + scanned PDF invoices:

| Metric | Result |
| :--- | :--- |
| **Compiled mapping execution** (profile + Polars) | **18 ms** P50 · **26 ms** P95 |
| **End-to-end invoice worker latency** | **2.2 s** P50 · **2.9 s** P95 |
| **Invoice anomaly detection** (precision / recall) | **100% / 100%** (0 false positives) |
| **Schema & semantic drift recovery** | **100%** caught, patched & replayed |
| **PO line state accuracy** (`OPEN` / `PARTIALLY_FULFILLED` / `CLOSED`) | **100%** across split shipments |

---

## Key Capabilities

* **Zero-code customer onboarding:** Profiles unseen CSV, XLSX, or JSON exports and drafts a mapping in a constrained transform DSL (`trim`, `strip_currency`, `to_decimal`, `multiply`, `parse_date`). Operators validate against a 20-row live preview in **Mapping Studio** before compiling it to Polars.
* **Two-tier drift quarantine & recovery:** Renamed columns or silent format shifts (e.g., `10-Jan-27` changing to `2027-01-10`) automatically quarantine the batch. The LLM drafts a targeted patch, and approval is blocked if a dry-run shows the file would still fail validation.
* **Exact `Decimal` 3-way matching:** Validates line-item and total math, duplicate invoices, unknown POs/SKUs, closed POs, vendor/currency mismatches, >2% unit price variance, and cumulative over-billing across split shipments.
* **Resilient document extraction:** Routes digital PDFs to a text model and scans to a vision model, automatically falling back to local OCR (**RapidOCR**) if the vision provider is unreachable - surfacing the fallback state directly to the reviewer.
* **Provider-agnostic LLM layer:** Supports Google Gemini (default) and NVIDIA NIM behind a single `LLM_PROVIDER` switch.
* **Auditable human-in-the-loop review:** Reviewer edits in the side-by-side PDF console are logged to `audit_corrections` and classified as `EXTRACTION_ERROR` or `DOCUMENT_ERROR` to track real field-level extraction accuracy.

---

## Architecture & Pipeline

```mermaid
flowchart TD

operator(("Operator"))

subgraph console["Operator console (React)"]
  ui["Console UI<br/>onboarding · mapping studio · invoice queue · metrics"]
end

subgraph runtime["Backend"]
  api["FastAPI routes"]
  redis["Redis queue"]
  worker["Job worker"]
end

subgraph logic["Processing"]
  erp["ERP onboarding<br/>profiling · drift · mapping DSL"]
  invoice["Invoice reconciliation<br/>PDF extraction · checks · audit"]
end

subgraph data["Supabase"]
  postgres[("Postgres")]
  storage[("Storage")]
end

llm["LLM provider"]
ocr["Local OCR"]

operator -->|uses| ui
ui -->|API calls & uploads| api
api -->|stores files| storage
api -->|writes rows| postgres
api -->|enqueues jobs| redis
redis -->|dispatches| worker
worker --> erp
worker --> invoice
erp -->|mapping drafts| llm
invoice -->|reads PDFs| llm
invoice -.->|fallback| ocr
worker -->|reads PDFs| storage
worker -->|reads/writes records| postgres

classDef blue fill:#dbeafe,stroke:#2563eb,color:#172554
classDef rose fill:#ffe4e6,stroke:#e11d48,color:#881337
classDef mint fill:#dcfce7,stroke:#16a34a,color:#14532d
classDef indigo fill:#e0e7ff,stroke:#4f46e5,color:#312e81
class ui blue
class api,redis,worker,postgres,storage rose
class erp,invoice mint
class operator,llm,ocr indigo
```

### Engineering Design Notes

* **Schema-aware profiling:** The profiler detects header rows within the first 10 lines, fingerprints normalized schemas using SHA-256, and sends only column metadata and distinct value-shape samples to the LLM instead of raw exports.
* **Constrained DSL compilation:** The LLM outputs JSON specifications containing whitelisted transforms, never arbitrary Python. Approved specifications compile into Polars expressions, with malformed values surfaced as coercion warnings rather than runtime crashes.
* **Precision-safe arithmetic:** Polars processes values at `Decimal(38, 9)`, Python applies final `ROUND_HALF_UP` rounding, Postgres persists `NUMERIC`, and the reconciler performs all checks using `Decimal`.
* **Structural vs. semantic drift:** *Structural drift* detects changed headers using Jaccard similarity $\ge 0.60$ against active specifications, enabling diff-assisted patches. *Semantic drift* detects known schemas with coercion failures exceeding $5\%$ of non-empty values.
* **Concurrency-safe reconciliation:** Reconciliation acquires a transaction-scoped `pg_advisory_xact_lock` per `(client, PO)` to prevent concurrent workers from jointly over-billing split shipments.
* **Storage & deduplication:** Duplicate invoices are rejected using file SHA-256 and `(vendor, invoice_number)` checks. Raw PDFs reside in private object storage, accessed through 1-hour signed URLs, with PostgreSQL RLS enabled.

---

## Tech Stack

* **Backend & Workers:** Python 3.11+, FastAPI, Pydantic v2, Polars, SQLAlchemy 2 (async), arq, Redis
* **Database & Storage:** Supabase (PostgreSQL + Private Object Storage)
* **AI & Document Parsing:** Google Gemini / NVIDIA NIM (OpenAI-compatible client), PyMuPDF, RapidOCR
* **Frontend:** React 19, TypeScript, Vite, Tailwind CSS 4

---

## Quick Start

### 1. Prerequisites & Environment

Requires **Python 3.11+**, **Node 20+**, **Redis**, a **Supabase** project, and a **Gemini API key**.

```bash
python -m venv .venv
.venv\Scripts\activate                       # (use `source .venv/bin/activate` on macOS/Linux)
pip install -r backend/requirements.txt
cp .env.example .env                         # Add Supabase credentials and GEMINI_API_KEY
```

### 2. Database & Storage Setup

1. In Supabase Storage, create a **private** bucket named `hermes-docs`.
2. Open the Supabase SQL Editor and run `backend/schema.sql` (idempotent; safe to re-run).

### 3. Run Services

Start the API, worker, and React console from the repository root:

```bash
uvicorn backend.app.main:app --port 8000     # API & Swagger docs at http://localhost:8000/docs
arq backend.app.worker.WorkerSettings        # Background queue worker
cd frontend && npm install && npm run dev    # Operator console at http://localhost:5173
```

---

## Tests & Benchmarks

```bash
pytest backend/tests                         # Unit tests (set TEST_DATABASE_URL to include integration tests)
cd frontend && npm test                      # Frontend component & state tests
python -m backend.scripts.generate_chaos     # Generate synthetic multi-ERP & invoice test suite
python -m backend.scripts.run_benchmark      # Run full benchmark against :8000 + worker (--keep-client to inspect)
```

`test_api.py` exercises the real FastAPI routes and `arq` worker jobs against an isolated Postgres schema and runs automatically in GitHub Actions CI on every push.

---

## Configuration

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LLM_PROVIDER` | `gemini` | `gemini` or `nim` (only the active provider's API key is required) |
| `REDIS_URL` | `redis://127.0.0.1:6379` | Shared Redis queue URL for FastAPI and `arq` |
| `OCR_FALLBACK` | `true` | Falls back to local RapidOCR if vision extraction fails |
| `LLM_MAX_RETRIES` | `6` (Gemini) / `2` (NIM) | Per-call SDK retry ceiling for rate-limit resilience |
| `MAX_UPLOAD_MB` | `25` | Maximum file upload size |

---

## API Reference

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` / `POST` / `DELETE` | `/clients`, `/clients/{id}` | Manage customer workspaces and cascade-delete data/files |
| `POST` | `/onboarding/upload` | Queue an ERP export (`202 QUEUED`) for mapping or drift analysis |
| `POST` | `/onboarding/specs/preview` | Dry-run a transform DSL spec against the first 20 rows |
| `POST` | `/onboarding/specs/approve` | Commit a versioned mapping spec and ingest the full batch |
| `GET` | `/onboarding/batches`, `/onboarding/batches/{id}` | Poll batch status, drift diffs, and coercion warnings |
| `POST` | `/invoices/upload` | Queue an invoice PDF (`202 QUEUED`) or return existing record if duplicate |
| `GET` | `/invoices`, `/invoices/{id}` | Fetch invoice queue and detail payload with a 1-hour signed PDF URL |
| `POST` | `/invoices/{id}/resolve` | Submit reviewer edits, log `audit_corrections`, and refresh PO status |
| `GET` | `/metrics/summary` | Retrieve auto-approval rate, compiled latency, and extraction accuracy |
| `GET` | `/health` | Independent health checks for Postgres, Storage, LLM, and Redis (`503` if Redis is down) |

---

