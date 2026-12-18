# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
The primary user is a **forward-deployed engineer (FDE)** onboarding a new customer. The FDE uploads the customer's ERP purchase-order exports, reviews and approves the LLM-drafted mapping, recovers batches when the customer's export format drifts, and runs the customer's vendor invoices through reconciliation. The accounts-payable review step (approving or correcting flagged invoices) is part of what the FDE demonstrates and verifies; it is not a separate audience.

The product is a resume project. The people who need to be convinced are a **hiring panel watching a live demo or walkthrough video** (recruiters and engineers). Within a few minutes, the console must read as a real operations tool used at a customer site.

## Product Purpose
HermesRecon AI turns messy customer data into trustworthy reconciled records without per-customer integration code:
- **ERP onboarding:** profile any CSV, XLSX or JSON PO export, have an LLM draft a mapping in a constrained transform DSL, approve it once, then run every later batch through compiled Polars expressions with no LLM call.
- **Drift self-healing:** renamed columns (structural drift) and silent format changes (semantic drift) quarantine the batch; the LLM drafts a patch for one-click approval and replay.
- **Invoice 3-way reconciliation:** vendor PDFs (digital or scanned) are deduplicated by hash, extracted, and checked against canonical POs with exact decimal math across 9 discrepancy codes.

Success in a demo means the panel sees, end to end: the LLM drafts once, deterministic code takes over, drift is caught and fixed, and bad invoices are flagged correctly.

## Positioning
The LLM is used only where judgement is needed (mapping a new schema, reading a PDF); Python and SQL own every calculation, status change and policy check. Recurring batches never call the LLM, every financial check is reproducible, and operator corrections are logged as a labelled dataset (`EXTRACTION_ERROR` vs `DOCUMENT_ERROR`).

## Operating Context
- Run locally: FastAPI on :8000, Vite console on :5173 (`README.md`).
- Live backends: Supabase Postgres + private Storage bucket, NVIDIA NIM (text model `nemotron-3.5-bolt-e4b`, vision model `nemotron-3-nano-omni-30b-a3b-reasoning`).
- Demo material is the generated chaos dataset (`backend/scripts/chaos_data/`): Indian business context with INR, lakh-grouped prices, Indian vendor names and DD/MM-style dates.

## Capabilities and Constraints
- Console surfaces: client picker, ERP onboarding panel and batch list, Mapping Studio (per-field source or constant, ordered transforms, LLM confidence, live 20-row preview with coercion warnings), Drift Diff modal (missing/new columns, rename hints, v1 → patch comparison, Approve Patch & Replay), Invoice Queue (status filters, discrepancy badges), split-screen Invoice Reviewer (signed-URL PDF beside editable fields, live arithmetic checks, per-field "error is on the document" toggle), Ops Metrics bar polled every 10 s.
- Terminology: mapping spec, spec version, header fingerprint, structural / semantic drift, `DRIFT_QUARANTINED`, `AUTO_APPROVED`, `NEEDS_REVIEW`, discrepancy codes (`MATH_MISMATCH`, `DUPLICATE_INVOICE`, `PO_NOT_FOUND`, `UNKNOWN_SKU`, `PO_CLOSED`, `PRICE_VARIANCE`, `QTY_OVERBILL`, ...), PO line status `OPEN` / `PARTIALLY_FULFILLED` / `CLOSED`.
- Stack (existing): React 19, TypeScript, Vite, Tailwind CSS 4, Lucide icons.
- **Light and dark mode are both required.**
- No authentication; single operator.
- Known gap: `/onboarding/specs/approve` does not run the semantic-drift check, so a rare bad LLM draft can be approved and then quarantine on the next upload (`.10x/status.md`).

## Evidence on Hand
- Benchmark on 2026-12-18 against live Supabase + NIM: 100% mapping (25/25 fields), 100% loaded values (51/51), drift detection and recovery 2/2, invoices 25/25 exact including 3 scanned, 0 false positives or negatives, PO status 17/17, compiled batch P50/P95 13/20 ms, invoice processing P50/P95 3.5/8.6 s. Earlier runs on 2026-12-13 in `README.md`.
- These come from a small synthetic dataset. No real customer data, users, testimonials or deployments exist; do not imply any.

## Product Principles
1. LLM drafts, code decides: every number shown must come from deterministic computation, and the UI should make that boundary visible.
2. Nothing silent: quarantine, flag and show the evidence (failing values, diffs, discrepancy codes) rather than quietly loading or approving.
3. A human approves every LLM output before it becomes the source of truth.
4. Every operator correction is recorded and attributed (extraction error vs document error).
5. Demo-legible: a newcomer should follow the pipeline's story without narration.
