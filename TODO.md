# TODO

Everything implemented so far is recorded in `STATUS.md`; this file holds only what is left.

## Open

- [ ] Validate on real exports: run the pipeline against genuine ERP exports and vendor invoices — the chaos benchmark is a small synthetic set, so its 100% scores are a regression baseline, not real-world accuracy (`README.md`)
- [ ] Regression suite from `audit_corrections`: export operator corrections into a golden test suite to benchmark prompt/model upgrades against real historical edge cases (`ARCHITECTURE.md` §5)
- [ ] Async worker queue (Celery/ARQ + Redis): move Polars batch execution and multimodal PDF extraction behind a task queue so HTTP uploads no longer wait on extraction (`ARCHITECTURE.md` §5)
- [ ] Fuzzy SKU resolution (pgvector): embeddings on `canonical_purchase_orders(description, sku)` for semantic fallback matching when vendor invoices use slightly different part descriptions than internal ERP SKUs (`ARCHITECTURE.md` §5)
