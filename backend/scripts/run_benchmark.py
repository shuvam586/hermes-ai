"""
End-to-end benchmark against a running API (uvicorn backend.app.main:app --port 8000).

Run from the repo root:  python -m backend.scripts.run_benchmark [--repeats N]

Each run creates a fresh benchmark client and deletes it (rows + storage files)
when finished, unless --keep-client is given. PDFs get a per-run trailer so their
SHA-256 differs from earlier runs (file-hash dedup is global), while the bytes
stay identical within a run so the exact-duplicate check is meaningful.

Reports:
  * Schema mapping accuracy   - LLM draft source column vs ground truth, per field
  * Canonical value accuracy  - loaded qty / price / date vs ground truth, per cell
  * Drift detection & recovery rate (structural + semantic)
  * Invoice status precision / recall, and per-code precision / recall
  * P50 / P95 latency: deterministic compile (profile + Polars) and full request
"""
import argparse
import asyncio
import json
import statistics
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import text

from backend.app.db import AsyncSessionLocal, engine
from backend.app.storage import storage_service

BASE_URL = "http://127.0.0.1:8000"
CHAOS_DIR = Path(__file__).resolve().parent / "chaos_data"
REPORT_PATH = Path(__file__).resolve().parent / "benchmark_report.json"

# Tracks the active run's client so main() can clean it up even if the run fails.
_ACTIVE_CLIENT_ID: str | None = None
_ACTIVE_CLIENT_DELETED = False


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]


def _ratio(num: int, den: int) -> float:
    return round(num / den * 100, 1) if den else 0.0


async def _create_client() -> str:
    global _ACTIVE_CLIENT_ID, _ACTIVE_CLIENT_DELETED
    cid = str(uuid4())
    _ACTIVE_CLIENT_ID = cid
    _ACTIVE_CLIENT_DELETED = False
    async with AsyncSessionLocal() as db:
        await db.execute(
            text("INSERT INTO clients (id, name, code) VALUES (:id, :name, :code)"),
            {"id": cid, "name": "Benchmark Enterprise Ltd", "code": f"BENCH_{cid[:8].upper()}"},
        )
        await db.commit()
    return cid


async def _delete_client(client_id: str) -> None:
    """Remove a benchmark client, its cascaded rows, and its storage files (best-effort)."""
    global _ACTIVE_CLIENT_DELETED
    _ACTIVE_CLIENT_DELETED = True
    async with AsyncSessionLocal() as db:
        paths = (
            await db.execute(
                text("SELECT storage_path FROM ingestion_batches WHERE client_id = :c "
                     "UNION ALL SELECT storage_path FROM invoices WHERE client_id = :c"),
                {"c": client_id},
            )
        ).scalars().all()
        await db.execute(text("DELETE FROM clients WHERE id = :c"), {"c": client_id})
        await db.commit()
    if paths:
        try:
            await storage_service.remove_files([p for p in paths if p])
        except Exception:
            pass  # DB is consistent; leftover files are harmless clutter
    print(f"Deleted benchmark client {client_id} ({len(paths)} storage files removed, best-effort)")


async def _loaded_rows(client_id: str) -> dict[tuple[str, str], dict]:
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            text("""
                SELECT po_number, sku, ordered_qty, unit_price, expected_delivery_date
                FROM canonical_purchase_orders WHERE client_id = :c
            """),
            {"c": client_id},
        )
        return {(r["po_number"], r["sku"]): dict(r) for r in res.mappings().all()}


async def _po_status(client_id: str) -> dict[tuple[str, str], str]:
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            text("SELECT po_number, sku, status FROM canonical_purchase_orders WHERE client_id = :c"),
            {"c": client_id},
        )
        return {(r.po_number, r.sku): r.status for r in res}


async def _correction_types(invoice_id: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        res = await db.execute(
            text("SELECT correction_type FROM audit_corrections WHERE invoice_id = :i ORDER BY field_path"),
            {"i": invoice_id},
        )
        return [r[0] for r in res]


async def _upload(http: httpx.AsyncClient, client_id: str, path: Path, mime: str) -> dict:
    res = await http.post(
        "/onboarding/upload",
        data={"client_id": client_id},
        files={"file": (path.name, path.read_bytes(), mime)},
    )
    res.raise_for_status()
    return res.json()


async def _approve(http: httpx.AsyncClient, body: dict) -> dict:
    res = await http.post(
        "/onboarding/specs/approve",
        json={"batch_id": body["batch_id"], "spec_payload": body["draft_spec"]},
    )
    res.raise_for_status()
    return res.json()


async def run_benchmark(repeats: int, cleanup_client: bool = True) -> dict:
    gt = json.loads((CHAOS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    client_id = await _create_client()
    run_tag = uuid4().hex
    print(f"\n=== HermesRecon AI End-to-End Benchmark (client_id={client_id}) ===\n")
    report: dict = {"client_id": client_id}

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=300.0) as http:
        # ---------------- 1. Cold-start onboarding + mapping accuracy ----------------
        map_hits = map_total = 0
        mapping_detail = []
        for item in gt["onboarding"]:
            path = CHAOS_DIR / "erp" / item["filename"]
            body = await _upload(http, client_id, path, item["mime"])
            if body["status"] != "PENDING_MAPPING":
                raise SystemExit(f"{item['filename']}: expected PENDING_MAPPING, got {body['status']}")

            drafted = {m["target_field"]: m.get("source_col") for m in body["draft_spec"]["column_mappings"]}
            for target, expected_col in item["expected_mapping"].items():
                got = drafted.get(target)
                ok = (got or "").strip().lower() == expected_col.lower()
                map_hits += ok
                map_total += 1
                if not ok:
                    mapping_detail.append(f"{item['filename']}: {target} -> {got!r} (expected {expected_col!r})")

            approved = await _approve(http, body)
            warn = len(body.get("coercion_warnings") or [])
            print(
                f"[ONBOARDED] {item['filename']:<28} rows_loaded={approved['rows_loaded']}/{approved['rows_total']} "
                f"| spec v{approved['version']} | preview coercion warnings={warn}"
            )

        # ---------------- 2. Repeat batches: zero-LLM compiled execution latency ----------------
        compile_ms: list[float] = []
        request_ms: list[float] = []
        for item in gt["onboarding"]:
            path = CHAOS_DIR / "erp" / item["filename"]
            for _ in range(repeats):
                t0 = time.perf_counter()
                body = await _upload(http, client_id, path, item["mime"])
                request_ms.append((time.perf_counter() - t0) * 1000)
                if body["status"] != "COMPLETED":
                    raise SystemExit(f"{item['filename']} repeat: expected COMPLETED, got {body['status']}")
                compile_ms.append(float(body["compile_ms"]))

        # ---------------- 3. Canonical value accuracy ----------------
        loaded = await _loaded_rows(client_id)
        cell_hits = cell_total = 0
        value_detail = []
        for exp in gt["expected_canonical_rows"]:
            row = loaded.get((exp["po_number"], exp["sku"]))
            checks = {
                "ordered_qty": (Decimal(exp["ordered_qty"]), row and row["ordered_qty"]),
                "unit_price": (Decimal(exp["unit_price"]), row and row["unit_price"]),
                "expected_delivery_date": (
                    exp["expected_delivery_date"],
                    row and row["expected_delivery_date"] and row["expected_delivery_date"].isoformat(),
                ),
            }
            for name, (want, got) in checks.items():
                ok = got is not None and got == want
                cell_hits += ok
                cell_total += 1
                if not ok:
                    value_detail.append(f"{exp['po_number']}/{exp['sku']} {name}: got {got}, expected {want}")

        # ---------------- 4. Drift detection & self-healing ----------------
        drift_caught = drift_recovered = 0
        drift_detail = []
        for item in gt["drift"]:
            body = await _upload(http, client_id, CHAOS_DIR / "erp" / item["filename"], "text/csv")
            got_type = (body.get("drift_report") or {}).get("drift_type")
            caught = body["status"] == "DRIFT_QUARANTINED" and got_type == item["expected_drift_type"]
            drift_caught += caught
            healed = {}
            if body["status"] == "DRIFT_QUARANTINED":
                healed = await _approve(http, body)
                if healed["rows_loaded"] == item["rows"]:
                    drift_recovered += 1
            drift_detail.append({
                "file": item["filename"], "expected": item["expected_drift_type"], "got": got_type,
                "status": body["status"], "rename_candidates": (body.get("drift_report") or {}).get("rename_candidates"),
                "healed_rows": f"{healed.get('rows_loaded')}/{item['rows']}",
            })
            print(
                f"[DRIFT] {item['filename']:<30} expected={item['expected_drift_type']:<10} got={got_type} "
                f"-> healed v{healed.get('version')} rows={healed.get('rows_loaded')}/{item['rows']}"
            )

        # ---------------- 5. Invoices: extraction + reconciliation ----------------
        print()
        tp = fp = fn = tn = 0
        code_tp = code_fp = code_fn = 0
        invoice_detail = []
        invoice_ms: list[float] = []
        trailer = f"\n%benchmark-run {run_tag}\n".encode()
        first_upload: tuple[bytes, str, str] | None = None
        invoice_ids: list[tuple[str, str]] = []

        for item in gt["invoices"]:
            pdf = (CHAOS_DIR / "invoices" / item["filename"]).read_bytes() + trailer
            res = await http.post(
                "/invoices/upload",
                data={"client_id": client_id},
                files={"file": (item["filename"], pdf, "application/pdf")},
            )
            res.raise_for_status()
            body = res.json()
            if first_upload is None:
                first_upload = (pdf, item["filename"], body["invoice_id"])
            invoice_ids.append((item["filename"], body["invoice_id"]))
            invoice_ms.append(float(body.get("processing_ms") or 0))

            pred_status, exp_status = body["status"], item["expected_status"]
            pred_codes = {d["code"] for d in body.get("discrepancies", [])}
            exp_codes = set(item["expected_codes"])

            if exp_status == "NEEDS_REVIEW":
                tp += pred_status == "NEEDS_REVIEW"
                fn += pred_status == "AUTO_APPROVED"
            else:
                fp += pred_status == "NEEDS_REVIEW"
                tn += pred_status == "AUTO_APPROVED"
            code_tp += len(exp_codes & pred_codes)
            code_fp += len(pred_codes - exp_codes)
            code_fn += len(exp_codes - pred_codes)

            ok = pred_status == exp_status and pred_codes == exp_codes
            invoice_detail.append({
                "file": item["filename"], "mode": body.get("extraction_mode"), "expected_status": exp_status,
                "status": pred_status, "expected_codes": sorted(exp_codes), "codes": sorted(pred_codes), "ok": ok,
            })
            print(
                f"[{'OK' if ok else 'MISMATCH':<8}] {item['filename']:<36} {body.get('extraction_mode') or '-':<6} "
                f"pred={pred_status:<13} exp={exp_status:<13} codes={sorted(pred_codes)}"
            )

        # Exact re-upload of identical bytes must short-circuit on the file hash
        pdf, fname, first_id = first_upload
        res = await http.post(
            "/invoices/upload", data={"client_id": client_id},
            files={"file": (fname, pdf, "application/pdf")},
        )
        res.raise_for_status()
        dedup = res.json()
        idempotent = bool(dedup.get("deduplicated")) and dedup.get("invoice_id") == first_id

        # ---------------- 6. PO status transitions after the run ----------------
        po_status = await _po_status(client_id)
        po_hits = 0
        po_detail = []
        for exp in gt["expected_po_status"]:
            got = po_status.get((exp["po_number"], exp["sku"]))
            po_hits += got == exp["expected_status"]
            if got != exp["expected_status"]:
                po_detail.append(f"{exp['po_number']}/{exp['sku']}: {got} (expected {exp['expected_status']})")

        # ---------------- 7. Operator resolve: document error vs extraction error ----------------
        # Invoice 21's total is wrong on the PDF itself; approving it with the fix marked
        # as a document error must log DOCUMENT_ERROR and bill 20 more units on PO-1005.
        target = next(i for i in invoice_ids if i[0].startswith("inv_21"))
        detail = (await http.get(f"/invoices/{target[1]}")).json()
        corrected = detail["raw_extraction"]
        corrected["total_amount"] = str(Decimal(corrected["subtotal"]) + Decimal(corrected["tax_amount"]))
        res = await http.post(
            f"/invoices/{target[1]}/resolve",
            json={"decision": "APPROVED", "corrected_data": corrected,
                  "reviewer_note": "benchmark: vendor total wrong on PDF",
                  "document_error_fields": ["total_amount"]},
        )
        res.raise_for_status()
        resolved = res.json()
        types = await _correction_types(target[1])
        po_after = (await _po_status(client_id)).get(("PO-1005", "SKU-505"))
        resolve_ok = (
            resolved["status"] == "APPROVED"
            and types == ["DOCUMENT_ERROR"]
            and po_after == "PARTIALLY_FULFILLED"
        )

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    report.update({
        "schema_mapping_accuracy_pct": _ratio(map_hits, map_total),
        "schema_mapping_fields": f"{map_hits}/{map_total}",
        "schema_mapping_misses": mapping_detail,
        "canonical_value_accuracy_pct": _ratio(cell_hits, cell_total),
        "canonical_value_cells": f"{cell_hits}/{cell_total}",
        "canonical_value_misses": value_detail,
        "drift_detection_rate_pct": _ratio(drift_caught, len(gt["drift"])),
        "drift_recovery_rate_pct": _ratio(drift_recovered, len(gt["drift"])),
        "drift": drift_detail,
        "invoice_status": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "discrepancy_precision_pct": round(precision * 100, 1),
        "discrepancy_recall_pct": round(recall * 100, 1),
        "code_precision_pct": _ratio(code_tp, code_tp + code_fp),
        "code_recall_pct": _ratio(code_tp, code_tp + code_fn),
        "exact_invoice_match": f"{sum(i['ok'] for i in invoice_detail)}/{len(invoice_detail)}",
        "hash_idempotency": idempotent,
        "po_status_accuracy": f"{po_hits}/{len(gt['expected_po_status'])}",
        "po_status_misses": po_detail,
        "resolve_document_error": {"ok": resolve_ok, "correction_types": types, "po_1005_after": po_after},
        "invoices": invoice_detail,
        "latency_ms": {
            "samples": len(compile_ms),
            "compile_p50": round(_pct(compile_ms, 50), 2),
            "compile_p95": round(_pct(compile_ms, 95), 2),
            "request_p50": round(_pct(request_ms, 50), 1),
            "request_p95": round(_pct(request_ms, 95), 1),
            "invoice_p50": round(_pct(invoice_ms, 50), 1),
            "invoice_p95": round(_pct(invoice_ms, 95), 1),
        },
    })

    lat = report["latency_ms"]
    print("\n======================= BENCHMARK SUMMARY =======================")
    print(f"Schema Mapping Accuracy (LLM draft)  : {report['schema_mapping_accuracy_pct']}% ({report['schema_mapping_fields']} fields)")
    print(f"Canonical Value Accuracy (loaded)    : {report['canonical_value_accuracy_pct']}% ({report['canonical_value_cells']} cells)")
    print(f"Drift Detection / Recovery           : {report['drift_detection_rate_pct']}% / {report['drift_recovery_rate_pct']}%")
    print(f"Discrepancy Precision / Recall       : {report['discrepancy_precision_pct']}% / {report['discrepancy_recall_pct']}% "
          f"(TP={tp} FP={fp} FN={fn} TN={tn})")
    print(f"Failure Code Precision / Recall      : {report['code_precision_pct']}% / {report['code_recall_pct']}%")
    print(f"Exact Invoice Matches (status+codes) : {report['exact_invoice_match']}")
    print(f"SHA-256 Re-upload Idempotency        : {'PASS' if idempotent else 'FAIL'}")
    print(f"PO Status Transitions                : {report['po_status_accuracy']} lines correct")
    print(f"Resolve as Document Error            : {'PASS' if resolve_ok else 'FAIL'} ({types}, PO-1005 -> {po_after})")
    print(f"Compiled Batch P50 / P95 ({lat['samples']} runs)   : {lat['compile_p50']} / {lat['compile_p95']} ms (profile + Polars only)")
    print(f"Repeat Upload Request P50 / P95      : {lat['request_p50']} / {lat['request_p95']} ms (incl. storage + DB)")
    print(f"Invoice Processing P50 / P95         : {lat['invoice_p50']} / {lat['invoice_p95']} ms")
    for line in mapping_detail + value_detail + po_detail:
        print(f"  miss: {line}")
    print("=================================================================")
    REPORT_PATH.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"Full report: {REPORT_PATH}\n")
    if cleanup_client:
        await _delete_client(client_id)
    else:
        print(f"Kept benchmark client {client_id} (--keep-client)\n")
    return report


async def main(repeats: int, keep_client: bool = False) -> None:
    engine.echo = False
    try:
        await run_benchmark(repeats, cleanup_client=not keep_client)
    finally:
        # Failure path: run_benchmark's own cleanup never ran, so its client would leak.
        if not keep_client and _ACTIVE_CLIENT_ID and not _ACTIVE_CLIENT_DELETED:
            await _delete_client(_ACTIVE_CLIENT_ID)
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=7, help="repeat uploads per ERP file for latency")
    parser.add_argument("--keep-client", action="store_true",
                        help="keep the BENCH_* client and its data after the run (default: delete it)")
    args = parser.parse_args()
    asyncio.run(main(args.repeats, keep_client=args.keep_client))
