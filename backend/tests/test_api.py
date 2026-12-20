"""
Route and worker tests: the real FastAPI app, arq job functions, reconciler and
SQL against a real Postgres, with Storage and the LLM replaced by fakes and the
Redis queue replaced by running each job as soon as it is enqueued.

Needs TEST_DATABASE_URL (any Postgres 13+); skipped without it. Each run works in
its own throwaway schema, created from schema.sql and dropped at the end, so it
never touches existing tables. CI points it at a Postgres container; locally it
can point at the Supabase database.
"""
import asyncio
import json
import os
from collections import deque
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pymupdf
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.app import main, worker
from backend.app.config import async_database_url, get_db, storage_service
from backend.app.llm import llm_client
from backend.app.main import app
from backend.app.models import (
    ColumnMapping,
    ExtractedInvoice,
    ExtractedLineItem,
    MappingSpecPayload,
    TransformOp,
)

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL not set")

SCHEMA_SQL = (Path(__file__).resolve().parents[1] / "schema.sql").read_text(encoding="utf-8")


# ---------------------------------------------------------------- database

def _engine(schema: str):
    # search_path as a connection startup setting. A SET sent from a "connect" event
    # didn't last until the queries ran, so they missed the test schema's tables
    return create_async_engine(
        async_database_url(DB_URL),
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": f'"{schema}", public'}},
    )


async def _raw_execute(schema: str, sql: str) -> None:
    eng = _engine(schema)
    async with eng.connect() as conn:
        raw = (await conn.get_raw_connection()).driver_connection
        await raw.execute(sql)  # asyncpg runs a multi-statement script in one call
        await conn.commit()
    await eng.dispose()


@pytest.fixture(scope="module")
def schema():
    name = f"test_{uuid4().hex[:10]}"
    asyncio.run(_raw_execute("public", f'CREATE SCHEMA "{name}"'))
    try:
        asyncio.run(_raw_execute(name, SCHEMA_SQL))
        yield name
    finally:
        asyncio.run(_raw_execute("public", f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))


# ---------------------------------------------------------------- fakes

class FakeStorage:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def upload_bytes(self, path: str, data: bytes, content_type: str = "") -> None:
        self.files[path] = data

    async def download_bytes(self, path: str) -> bytes:
        return self.files[path]

    async def remove_files(self, paths: list[str]) -> int:
        return sum(self.files.pop(p, None) is not None for p in paths)

    async def get_signed_url(self, path: str, expires_in: int = 3600) -> str:
        return f"https://storage.test/{path}"

    async def bucket_exists(self) -> bool:
        return True


class FakeLLM:
    """Hands out queued responses by the model the caller asks for; an Exception in the queue is raised."""

    def __init__(self) -> None:
        self.specs: deque = deque()
        self.invoices: deque = deque()
        self.calls = 0

    def _next(self, queue: deque) -> Any:
        self.calls += 1
        item = queue.popleft()
        if isinstance(item, Exception):
            raise item
        return item

    async def generate_structured(self, system_prompt, user_prompt, response_model, model=None):
        return self._next(self.specs if response_model is MappingSpecPayload else self.invoices)

    async def extract_from_images(self, system_prompt, user_prompt, png_pages, response_model):
        return self._next(self.invoices)


@pytest.fixture
def env(schema, monkeypatch):
    """
    Wires the app and the worker to the test schema and the fakes; yields (run,
    storage, llm). An enqueued job runs right away, before the upload answers, so
    the row a test reads next is already processed.
    """
    storage, llm = FakeStorage(), FakeLLM()
    for name in ("upload_bytes", "download_bytes", "remove_files", "get_signed_url", "bucket_exists"):
        monkeypatch.setattr(storage_service, name, getattr(storage, name))
    for name in ("generate_structured", "extract_from_images"):
        monkeypatch.setattr(llm_client, name, getattr(llm, name))

    async def run_job_now(function: str, row_id: str) -> str:
        await getattr(worker, function)({}, row_id)
        return f"{function}:{row_id}"

    monkeypatch.setattr(main, "enqueue", run_job_now)

    def run(scenario):
        async def main_():
            eng = _engine(schema)
            sessions = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
            monkeypatch.setattr(worker, "AsyncSessionLocal", sessions)

            async def test_db():
                async with sessions() as s:
                    yield s

            app.dependency_overrides[get_db] = test_db
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
                    async with sessions() as db:
                        await scenario(http, db)
            finally:
                app.dependency_overrides.clear()
                await eng.dispose()

        asyncio.run(main_())

    yield run, storage, llm


# ---------------------------------------------------------------- helpers

CSV = (
    "PO Number,Vendor,Item,Qty,Rate,Delivery\n"
    "PO-1,Acme Ltd,SKU-1,10,\"1,000.00\",28/11/2026\n"
    "PO-1,Acme Ltd,SKU-1,5,\"1,000.00\",02/12/2026\n"      # same line again, later delivery
    "PO-1,Acme Ltd,SKU-2,4,250.00,28/11/2026\n"
    "PO-2,Acme Ltd,,3,10.00,28/11/2026\n"                  # no SKU: dropped
).encode()


def _spec(date_format: str = "%d/%m/%Y") -> MappingSpecPayload:
    m = lambda t, s, ops=(), **kw: ColumnMapping(target_field=t, source_col=s, confidence=0.9,
                                                 transforms=[TransformOp(op=o, **kw) for o in ops])
    return MappingSpecPayload(column_mappings=[
        m("po_number", "PO Number"), m("vendor_name", "Vendor"), m("sku", "Item"),
        m("ordered_qty", "Qty", ["to_decimal"]),
        m("unit_price", "Rate", ["remove_commas", "to_decimal"]),
        ColumnMapping(target_field="expected_delivery_date", source_col="Delivery", confidence=0.9,
                      transforms=[TransformOp(op="parse_date", format=date_format)]),
        ColumnMapping(target_field="currency", constant_value="INR", confidence=1.0),
    ])


def _invoice(number: str, qty: str, price: str = "1000.00", sku: str = "SKU-1", vendor: str = "Acme Limited",
             currency: str = "INR", po: str = "PO-1") -> ExtractedInvoice:
    total = (Decimal(qty) * Decimal(price)).quantize(Decimal("0.01"))
    return ExtractedInvoice(
        invoice_number=number, vendor_name=vendor, po_number=po, currency=currency,
        subtotal=total, tax_amount=Decimal("0.00"), total_amount=total, extraction_confidence=0.95,
        line_items=[ExtractedLineItem(sku=sku, description="Widget", qty=Decimal(qty),
                                      unit_price=Decimal(price), line_total=total)],
    )


def _pdf(tag: str) -> bytes:
    """A text PDF, unique per tag (the file hash is the dedup key). PyMuPDF stamps each build, so reuse the bytes for a repeat."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), f"Invoice {tag} " + "line item text " * 20)
    return doc.tobytes()


async def _client(http: httpx.AsyncClient) -> str:
    res = await http.post("/clients", json={"name": "Test Co", "code": f"T{uuid4().hex[:6]}"})
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


async def _upload(http, route: str, client_id: str, name: str, data: bytes, mime: str) -> httpx.Response:
    return await http.post(route, data={"client_id": client_id}, files={"file": (name, data, mime)})


async def _processed(http, route: str, client_id: str, name: str, data: bytes, mime: str) -> dict:
    """Uploads (202 QUEUED) and returns the row as GET shows it once the worker is done."""
    res = await _upload(http, route, client_id, name, data, mime)
    assert res.status_code == 202 and res.json()["status"] == "QUEUED", res.text
    body = res.json()
    path = f"/onboarding/batches/{body['batch_id']}" if "batch_id" in body else f"/invoices/{body['invoice_id']}"
    row = (await http.get(path)).json()
    assert row["status"] not in ("QUEUED", "PROCESSING"), row
    return row


async def _onboard(http, llm: FakeLLM, client_id: str) -> dict:
    llm.specs.append(_spec())
    up = await _processed(http, "/onboarding/upload", client_id, "pos.csv", CSV, "text/csv")
    assert up["status"] == "PENDING_MAPPING", up
    res = await http.post("/onboarding/specs/approve", json={"batch_id": up["id"], "spec_payload": up["draft_spec"]})
    assert res.status_code == 200, res.text
    return res.json()


async def _po(db: AsyncSession, client_id: str, po: str, sku: str) -> dict:
    row = (await db.execute(
        text("SELECT ordered_qty, status, expected_delivery_date FROM canonical_purchase_orders "
             "WHERE client_id = :c AND po_number = :p AND sku = :s"),
        {"c": client_id, "p": po, "s": sku},
    )).mappings().one()
    await db.commit()
    return dict(row)


# ---------------------------------------------------------------- tests

def test_onboarding_draft_approve_and_compiled_reruns(env):
    run, storage, llm = env

    async def scenario(http, db):
        cid = await _client(http)
        llm.specs.append(_spec())
        up = await _processed(http, "/onboarding/upload", cid, "pos.csv", CSV, "text/csv")
        assert up["status"] == "PENDING_MAPPING" and up["error"] is None  # the draft runs

        preview = (await http.post("/onboarding/specs/preview",
                                   json={"batch_id": up["id"], "spec_payload": up["draft_spec"]})).json()
        assert len(preview["preview_rows"]) == 3 and len(preview["invalid_rows"]) == 1
        assert preview["blocking_fields"] == []

        done = (await http.post("/onboarding/specs/approve",
                                json={"batch_id": up["id"], "spec_payload": up["draft_spec"]})).json()
        assert (done["status"], done["rows_total"], done["rows_loaded"]) == ("COMPLETED", 4, 3)

        # The repeated PO-1/SKU-1 rows became one line: quantities added, earliest date kept
        line = await _po(db, cid, "PO-1", "SKU-1")
        assert line["ordered_qty"] == Decimal("15.000") and str(line["expected_delivery_date"]) == "2026-11-28"

        batch = (await http.get(f"/onboarding/batches/{up['id']}")).json()
        assert [r["po_number"] for r in batch["dropped_rows"]] == ["PO-2"]

        # Same headers again, even in another case: the compiled mapping runs, no LLM call
        calls = llm.calls
        for csv in (CSV, CSV.replace(b"PO Number,Vendor", b"po number, VENDOR")):
            again = await _processed(http, "/onboarding/upload", cid, "pos.csv", csv, "text/csv")
            assert (again["status"], again["rows_loaded"]) == ("COMPLETED", 3)
        assert llm.calls == calls

    run(scenario)


def test_drift_is_quarantined_and_a_patch_that_fixes_it_is_approved(env):
    run, storage, llm = env

    async def scenario(http, db):
        cid = await _client(http)
        await _onboard(http, llm, cid)
        iso = CSV.replace(b"28/11/2026", b"2026-11-28").replace(b"02/12/2026", b"2026-12-02")

        llm.specs.append(_spec())  # a "patch" that changes nothing still fails the dates
        up = await _processed(http, "/onboarding/upload", cid, "pos.csv", iso, "text/csv")
        assert up["status"] == "DRIFT_QUARANTINED" and up["drift_report"]["drift_type"] == "SEMANTIC"

        refused = await http.post("/onboarding/specs/approve", json={"batch_id": up["id"], "spec_payload": up["draft_spec"]})
        assert refused.status_code == 422 and "expected_delivery_date" in refused.json()["detail"]

        fixed = _spec("%Y-%m-%d|%d/%m/%Y").model_dump(mode="json")
        ok = await http.post("/onboarding/specs/approve", json={"batch_id": up["id"], "spec_payload": fixed})
        assert ok.status_code == 200 and ok.json()["rows_loaded"] == 3

    run(scenario)


def test_invoice_lifecycle(env):
    run, storage, llm = env

    async def scenario(http, db):
        cid = await _client(http)
        await _onboard(http, llm, cid)

        # Clean invoice for 10 of 15: approved automatically, PO line partly billed
        llm.invoices.append(_invoice("A-1", "10"))
        pdf_a = _pdf("A-1")
        a = await _processed(http, "/invoices/upload", cid, "a.pdf", pdf_a, "application/pdf")
        assert a["status"] == "AUTO_APPROVED" and a["discrepancies"] == [] and a["extraction_mode"] == "TEXT"
        assert (await _po(db, cid, "PO-1", "SKU-1"))["status"] == "PARTIALLY_FULFILLED"

        # The same file again: answered from the first row, no second extraction
        calls = llm.calls
        dup = await _upload(http, "/invoices/upload", cid, "a.pdf", pdf_a, "application/pdf")
        assert dup.status_code == 200
        assert dup.json()["deduplicated"] and dup.json()["invoice_id"] == a["id"] and llm.calls == calls

        # 10 more would bill 20 of 15
        llm.invoices.append(_invoice("A-2", "10"))
        b = await _processed(http, "/invoices/upload", cid, "b.pdf", _pdf("A-2"), "application/pdf")
        assert b["status"] == "NEEDS_REVIEW" and [d["code"] for d in b["discrepancies"]] == ["QTY_OVERBILL"]

        # The reviewer corrects it to 5 and approves: the line is now fully billed
        corrected = b["raw_extraction"]
        corrected["line_items"][0].update(qty="5", line_total="5000.00")
        corrected.update(subtotal="5000.00", total_amount="5000.00")
        body = {"decision": "APPROVED", "corrected_data": corrected, "reviewer_note": "partial delivery"}
        first = (await http.post(f"/invoices/{b['id']}/resolve", json=body)).json()
        assert first["status"] == "APPROVED" and first["corrections_logged"] > 0
        assert (await _po(db, cid, "PO-1", "SKU-1"))["status"] == "CLOSED"

        # Resolving again replaces the corrections instead of adding them twice
        await http.post(f"/invoices/{b['id']}/resolve", json=body)
        count = (await db.execute(text("SELECT count(*) FROM audit_corrections WHERE invoice_id = :i"),
                                  {"i": b["id"]})).scalar()
        await db.commit()
        assert count == first["corrections_logged"]

        # Wrong currency and wrong vendor are each caught
        llm.invoices.append(_invoice("A-3", "1", sku="SKU-2", price="250.00", currency="USD"))
        usd = await _processed(http, "/invoices/upload", cid, "c.pdf", _pdf("A-3"), "application/pdf")
        assert [d["code"] for d in usd["discrepancies"]] == ["CURRENCY_MISMATCH"]
        llm.invoices.append(_invoice("A-4", "1", sku="SKU-2", price="250.00", vendor="Rogue Traders"))
        rogue = await _processed(http, "/invoices/upload", cid, "d.pdf", _pdf("A-4"), "application/pdf")
        assert [d["code"] for d in rogue["discrepancies"]] == ["VENDOR_MISMATCH"]

        summary = (await http.get("/metrics/summary")).json()
        assert summary  # the metrics query runs on the new data

    run(scenario)


def test_failed_invoice_is_processed_again_on_reupload(env):
    run, storage, llm = env

    async def scenario(http, db):
        cid = await _client(http)
        await _onboard(http, llm, cid)
        pdf = _pdf("RETRY-1")

        llm.invoices.append(RuntimeError("provider down"))
        failed = await _processed(http, "/invoices/upload", cid, "r.pdf", pdf, "application/pdf")
        assert failed["status"] == "FAILED" and "provider down" in failed["error"]
        rows = (await http.get("/invoices", params={"client_id": cid, "status": "FAILED"})).json()
        assert [r["id"] for r in rows] == [failed["id"]]

        llm.invoices.append(_invoice("R-1", "2"))
        retried = await _processed(http, "/invoices/upload", cid, "r.pdf", pdf, "application/pdf")
        assert retried["id"] == failed["id"] and retried["status"] == "AUTO_APPROVED" and retried["error"] is None

    run(scenario)


def test_bad_uploads_are_refused_before_anything_is_stored(env):
    run, storage, llm = env

    async def scenario(http, db):
        cid = await _client(http)
        cases = [
            ("/invoices/upload", str(uuid4()), "a.pdf", _pdf("X"), 404),     # unknown client
            ("/onboarding/upload", str(uuid4()), "a.csv", CSV, 404),
            ("/invoices/upload", cid, "a.pdf", b"not a pdf", 415),
            ("/onboarding/upload", cid, "a.txt", b"x", 415),
            ("/invoices/upload", cid, "a.pdf", b"", 400),
        ]
        for route, client_id, name, data, expected in cases:
            res = await _upload(http, route, client_id, name, data, "application/octet-stream")
            assert res.status_code == expected, (route, name, res.text)
        assert storage.files == {}

        # A file that can't be parsed is stored and queued, then fails in the worker
        bad_json = await _processed(http, "/onboarding/upload", cid, "a.json", b"{not json", "application/json")
        assert bad_json["status"] == "FAILED" and bad_json["error"].startswith("Couldn't read the file")

    run(scenario)


def test_health_reports_each_dependency(env):
    run, storage, llm = env

    async def scenario(http, db):
        async def models():
            return {llm_client.text_model, llm_client.vision_model}

        async def redis_up():
            return True

        llm_client.available_models = models  # instance attribute, removed below
        try:
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(main, "redis_ok", redis_up)
                body = (await http.get("/health")).json()
        finally:
            del llm_client.available_models
        assert body["status"] == "ok" and body["postgres"] and body["text_model_available"] and body["redis"]
        assert json.dumps(body)

    run(scenario)


def test_queue_outage_answers_503_and_marks_the_row_failed(env, monkeypatch):
    run, storage, llm = env

    async def redis_down(function: str, row_id: str) -> str:
        raise ConnectionError("Redis unreachable")

    monkeypatch.setattr(main, "enqueue", redis_down)

    async def scenario(http, db):
        cid = await _client(http)
        res = await _upload(http, "/invoices/upload", cid, "q.pdf", _pdf("Q-1"), "application/pdf")
        assert res.status_code == 503 and "Redis unreachable" in res.json()["detail"]
        [row] = (await http.get("/invoices", params={"client_id": cid})).json()
        assert row["status"] == "FAILED" and row["error"].startswith("Could not queue")

    run(scenario)
