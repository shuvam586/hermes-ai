# TODO

## Backend: done
- [x] `schema.sql` with indexes and RLS; applied to Supabase (only the 8 indexes were new)
- [x] `models.py` ORM models; `alembic check` reports no drift against the live DB
- [x] Exact `Decimal` numerics with `ROUND_HALF_UP`; NUMERIC overflow rows rejected
- [x] Semantic drift counts only newly introduced nulls; failing column's own samples
- [x] `rename_candidates` hints on structural drift
- [x] `coercion_warnings` on every preview response
- [x] `/resolve` diffs header and line items and replaces stored line items
- [x] Metrics: extraction accuracy %, drift recoveries, P95 batch latency
- [x] Strict JSON-schema structured output for text and vision LLM calls
- [x] Tests split by module (26 tests); pass on Python 3.12 and 3.14
- [x] Async engine pinned to asyncpg (bare `postgresql://` URLs picked psycopg, which fails on Windows)
- [x] LLM request timeout (90 s, 2 retries) instead of the SDK's 600 s
- [x] Cross-tenant fix: an exact file already uploaded by another client returns 409
- [x] Nested JSON order lines exploded to one row per line
- [x] Chaos set: 25 invoices (15 clean, 10 failures), 3 layouts, 3 scanned; 5 ERP files incl. semantic drift
- [x] Benchmark: measured mapping accuracy, loaded-value accuracy, P50/P95, per-code precision/recall, idempotency
- [x] Alembic (baseline revision = `schema.sql`); live DB at `0002`
- [x] Routes moved to the ORM (`metrics.py` stays SQL for its aggregates)
- [x] README, `.env.example`, ARCHITECTURE updated for NVIDIA NIM
- [x] `compile_ms` stored per batch (migration `0002`); `/metrics/summary` batch P50/P95 use it
- [x] PO line status (`OPEN` / `PARTIALLY_FULFILLED` / `CLOSED`) recomputed from approved quantities on auto-approve, resolve and ERP upsert, so `PO_CLOSED` now fires
- [x] `/resolve` takes `document_error_fields`; those corrections are `DOCUMENT_ERROR` and don't count against extraction accuracy

- [x] Connection handling: `pool_recycle=240` and the DB connection released before Storage/LLM calls (the pooler path drops connections idle 5–7 min)
- [x] React operator console: Mapping Studio, drift diff + replay, invoice queue, split-screen reviewer, metrics bar; checked in headless Edge
- [x] Backend support for the console: `/clients`, batch detail, preview profile + invalid rows, invoice `client_id` filter

## Open
- [ ] No frontend unit tests (checked by type-check, build and scripted headless-browser runs)
- [ ] Async worker queue: move Polars batch execution and multimodal PDF extraction behind a task queue (Celery / ARQ + Redis) so HTTP uploads no longer wait on extraction (`ARCHITECTURE.md` §5)
- [ ] Fuzzy entity & SKU resolution: `pgvector` embeddings on `canonical_purchase_orders(description, sku)` for semantic fallback matching (`ARCHITECTURE.md` §5)
- [ ] Automated regression testing from `audit_corrections`: export corrections into a golden test suite to benchmark prompt/model upgrades against real edge cases (`ARCHITECTURE.md` §5)
- [ ] Validate on real exports: the chaos benchmark is a small synthetic set — treat its 100% scores as a regression baseline, not real-world accuracy (`README.md`)
