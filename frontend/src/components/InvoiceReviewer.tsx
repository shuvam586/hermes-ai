import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { AlertOctagon, AlertTriangle, Check, CheckCircle2, ExternalLink, FileWarning, Plus, Trash2, X, XCircle } from "lucide-react";
import { api } from "../api";
import type { Discrepancy, ExtractedInvoice, ExtractedLineItem, InvoiceDetail } from "../api";
import { money, toNumber } from "../lib/format";
import { CODE_LABEL } from "./InvoiceQueue";
import { Button, ErrorNote, Spinner, StatusBadge, useToast } from "./ui";

// ---------------- Form model ----------------

const HEADER_FIELDS = [
  { key: "invoice_number", label: "Invoice number", mono: true },
  { key: "vendor_name", label: "Vendor" },
  { key: "vendor_tax_id", label: "Vendor tax ID (GSTIN)", mono: true },
  { key: "po_number", label: "PO number", mono: true },
  { key: "invoice_date", label: "Invoice date", type: "date" },
  { key: "currency", label: "Currency", mono: true },
] as const;

const TOTAL_FIELDS = [
  { key: "subtotal", label: "Subtotal" },
  { key: "tax_amount", label: "Tax" },
  { key: "total_amount", label: "Total" },
] as const;

const LINE_FIELDS = ["sku", "description", "qty", "unit_price", "line_total"] as const;
const NUMERIC = new Set(["subtotal", "tax_amount", "total_amount", "qty", "unit_price", "line_total"]);

type HeaderKey = (typeof HEADER_FIELDS)[number]["key"] | (typeof TOTAL_FIELDS)[number]["key"];
type LineKey = (typeof LINE_FIELDS)[number];
type FormLine = Record<LineKey, string>;
interface FormState {
  header: Record<HeaderKey, string>;
  lines: FormLine[];
}

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));

function toForm(inv: ExtractedInvoice): FormState {
  const header = {} as Record<HeaderKey, string>;
  for (const f of [...HEADER_FIELDS, ...TOTAL_FIELDS]) header[f.key] = str(inv[f.key as keyof ExtractedInvoice]);
  return {
    header,
    lines: inv.line_items.map((l) => Object.fromEntries(LINE_FIELDS.map((k) => [k, str(l[k])])) as FormLine),
  };
}

const nullIfBlank = (v: string) => (v.trim() === "" ? null : v.trim());

function fromForm(form: FormState, base: ExtractedInvoice): ExtractedInvoice {
  const h = form.header;
  return {
    invoice_number: nullIfBlank(h.invoice_number),
    vendor_name: nullIfBlank(h.vendor_name),
    vendor_tax_id: nullIfBlank(h.vendor_tax_id),
    po_number: nullIfBlank(h.po_number),
    invoice_date: nullIfBlank(h.invoice_date),
    currency: nullIfBlank(h.currency) ?? "INR",
    subtotal: nullIfBlank(h.subtotal),
    tax_amount: nullIfBlank(h.tax_amount),
    total_amount: nullIfBlank(h.total_amount),
    extraction_confidence: base.extraction_confidence,
    line_items: form.lines.map(
      (l): ExtractedLineItem => ({
        sku: nullIfBlank(l.sku),
        description: nullIfBlank(l.description),
        qty: nullIfBlank(l.qty),
        unit_price: nullIfBlank(l.unit_price),
        line_total: nullIfBlank(l.line_total),
      }),
    ),
  };
}

/** Same comparison as diff_extraction in backend/app/reconciler.py: numbers by value, text trimmed. */
function differs(key: string, a: string, b: string) {
  if (NUMERIC.has(key)) {
    const x = toNumber(a);
    const y = toNumber(b);
    if (x !== null && y !== null) return Math.abs(x - y) > 1e-9;
  }
  return a.trim() !== b.trim();
}

/** Field paths (backend format) that differ from the original extraction. */
function changedPaths(form: FormState, original: FormState): string[] {
  const out: string[] = [];
  for (const k of Object.keys(form.header) as HeaderKey[]) if (differs(k, form.header[k], original.header[k])) out.push(k);
  const n = Math.max(form.lines.length, original.lines.length);
  for (let i = 0; i < n; i++) {
    const a = form.lines[i];
    const b = original.lines[i];
    if (!a || !b) out.push(`line_items[${i}]`);
    else for (const k of LINE_FIELDS) if (differs(k, a[k], b[k])) out.push(`line_items[${i}].${k}`);
  }
  return out;
}

// ---------------- Live arithmetic checks ----------------

const TOL = 0.05;
const near = (a: number | null, b: number | null) => a !== null && b !== null && Math.abs(a - b) <= TOL;

function mathChecks(form: FormState) {
  const lineOk = form.lines.map((l) => {
    const q = toNumber(l.qty);
    const p = toNumber(l.unit_price);
    const t = toNumber(l.line_total);
    return q === null || p === null || t === null ? null : near(Math.round(q * p * 100) / 100, t);
  });
  const lineSum = form.lines.reduce((s, l) => s + (toNumber(l.line_total) ?? 0), 0);
  const sub = toNumber(form.header.subtotal);
  const tax = toNumber(form.header.tax_amount);
  const total = toNumber(form.header.total_amount);
  return {
    lineOk,
    lineSum,
    subtotalOk: form.lines.length && sub !== null ? near(lineSum, sub) : null,
    totalOk: sub !== null && tax !== null && total !== null ? near(sub + tax, total) : null,
    expectedTotal: sub !== null && tax !== null ? sub + tax : null,
  };
}

function MathCheck({ ok, title }: { ok: boolean | null; title: string }) {
  if (ok === null) return null;
  return ok ? (
    <CheckCircle2 className="size-4 text-emerald-500" aria-label={title} />
  ) : (
    <span title={title}>
      <XCircle className="size-4 text-red-500" />
    </span>
  );
}

// ---------------- Pieces ----------------

function Banner({ d }: { d: Discrepancy }) {
  const error = d.severity === "ERROR";
  return (
    <div
      className={`flex gap-2.5 rounded-md px-3 py-2 text-sm ring-1 ring-inset ${
        error ? "bg-red-50 text-red-800 ring-red-200" : "bg-amber-50 text-amber-900 ring-amber-200"
      }`}
    >
      {error ? <AlertOctagon className="mt-0.5 size-4 shrink-0 text-red-600" /> : <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-600" />}
      <div className="min-w-0">
        <p>
          <span className="font-semibold">{CODE_LABEL[d.code]}</span> · {d.message}
        </p>
        {(d.expected_value || d.actual_value) && (
          <p className="mt-0.5 font-mono text-xs opacity-80">
            {d.expected_value && <>expected {d.expected_value}</>}
            {d.expected_value && d.actual_value && " · "}
            {d.actual_value && <>got {d.actual_value}</>}
          </p>
        )}
      </div>
    </div>
  );
}

function DocErrorToggle({ path, on, onToggle }: { path: string; on: boolean; onToggle: (path: string) => void }) {
  return (
    <label
      className={`mt-1 inline-flex cursor-pointer items-center gap-1.5 text-[11px] select-none ${on ? "text-sky-700" : "text-zinc-500"}`}
      title="Tick when the PDF itself is wrong (e.g. the vendor's arithmetic), not the extraction. These fixes don't count against extraction accuracy."
    >
      <input type="checkbox" className="size-3 accent-sky-600" checked={on} onChange={() => onToggle(path)} />
      error is on the document
    </label>
  );
}

function fieldClass(flagged: boolean, changed: boolean) {
  if (changed) return "border-sky-400 bg-sky-50/60";
  if (flagged) return "border-red-300 bg-red-50/60";
  return "";
}

// ---------------- Reviewer ----------------

export function InvoiceReviewer({
  invoiceId,
  onClose,
  onResolved,
}: {
  invoiceId: string;
  onClose: () => void;
  onResolved: () => void;
}) {
  const notify = useToast();
  const [inv, setInv] = useState<InvoiceDetail | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [form, setForm] = useState<FormState | null>(null);
  const [original, setOriginal] = useState<FormState | null>(null);
  const [docErrors, setDocErrors] = useState<Set<string>>(new Set());
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState<"APPROVED" | "REJECTED" | null>(null);

  useEffect(() => {
    let live = true;
    api
      .getInvoice(invoiceId)
      .then((d) => {
        if (!live) return;
        setInv(d);
        // Editable invoices start from the raw extraction (the diff baseline);
        // resolved ones show the stored, possibly corrected, values.
        const editable = d.status === "NEEDS_REVIEW";
        const base: ExtractedInvoice = editable
          ? d.raw_extraction
          : { ...d.raw_extraction, ...pickStored(d), line_items: d.line_items };
        const f = toForm(base);
        setForm(f);
        setOriginal(toForm(d.raw_extraction));
      })
      .catch((e) => live && setLoadError(e));
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => {
      live = false;
      window.removeEventListener("keydown", onKey);
    };
  }, [invoiceId, onClose]);

  const editable = inv?.status === "NEEDS_REVIEW";
  const changed = useMemo(() => (form && original && editable ? changedPaths(form, original) : []), [form, original, editable]);
  const changedSet = new Set(changed);
  const flagged = new Set((inv?.discrepancies ?? []).map((d) => d.field_path));
  const checks = form ? mathChecks(form) : null;

  // Drop document-error marks for fields that are no longer changed
  useEffect(() => {
    setDocErrors((prev) => {
      const next = new Set([...prev].filter((p) => changed.includes(p)));
      return next.size === prev.size ? prev : next;
    });
  }, [changed]);

  const toggleDoc = (path: string) =>
    setDocErrors((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const setHeader = (k: HeaderKey, v: string) => setForm((f) => f && { ...f, header: { ...f.header, [k]: v } });
  const setLine = (i: number, k: LineKey, v: string) =>
    setForm((f) => f && { ...f, lines: f.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) });

  async function resolve(decision: "APPROVED" | "REJECTED") {
    if (!inv || !form) return;
    setSubmitting(decision);
    try {
      const res = await api.resolveInvoice(inv.id, {
        decision,
        corrected_data: fromForm(form, inv.raw_extraction),
        reviewer_note: note.trim() || null,
        document_error_fields: [...docErrors],
      });
      notify(
        "success",
        `Invoice ${decision === "APPROVED" ? "approved" : "rejected"}`,
        res.corrections_logged
          ? `${res.corrections_logged} correction${res.corrections_logged === 1 ? "" : "s"} logged (${res.document_corrections} on the document).`
          : "No field corrections.",
      );
      onResolved();
    } catch (e) {
      notify("error", "Could not resolve invoice", e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(null);
    }
  }

  const input = (path: string, value: string, onChange: (v: string) => void, opts: { mono?: boolean; type?: string; align?: "right" } = {}): ReactNode => (
    <input
      className={`input ${opts.mono ? "font-mono" : ""} ${opts.align === "right" ? "text-right tabular" : ""} ${fieldClass(flagged.has(path), changedSet.has(path))}`}
      type={opts.type ?? "text"}
      inputMode={NUMERIC.has(path.split(".").pop() ?? "") ? "decimal" : undefined}
      value={value}
      disabled={!editable}
      onChange={(e) => onChange(e.target.value)}
    />
  );

  return (
    <div className="fixed inset-0 z-40 flex flex-col bg-zinc-100">
      {/* Top bar */}
      <div className="flex items-center gap-3 border-b border-zinc-200 bg-surface px-4 py-2.5">
        <FileWarning className="size-5 text-zinc-400" />
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold text-zinc-900">
            {inv ? `${inv.invoice_number ?? "Invoice"} · ${inv.vendor_name ?? "unknown vendor"}` : "Loading invoice…"}
          </h2>
          {inv && (
            <p className="text-xs text-zinc-500">
              {money(inv.total_amount, inv.currency)} · extraction confidence {Math.round((toNumber(inv.extraction_confidence) ?? 0) * 100)}%
              {inv.extraction_mode === "OCR" && (
                <span className="text-amber-700">
                  {" "}· read with local OCR (vision model unavailable), check figures against the PDF
                </span>
              )}
            </p>
          )}
        </div>
        {inv && <StatusBadge status={inv.status} />}
        <div className="ml-auto flex items-center gap-2">
          {inv && (
            <a href={inv.signed_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-zinc-800">
              Open PDF <ExternalLink className="size-3.5" />
            </a>
          )}
          <button onClick={onClose} className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700" aria-label="Close">
            <X className="size-5" />
          </button>
        </div>
      </div>

      {loadError ? (
        <div className="p-6">
          <ErrorNote error={loadError} />
        </div>
      ) : !inv || !form ? (
        <Spinner label="Loading invoice and signed PDF URL…" />
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1.1fr)_minmax(460px,1fr)]">
          {/* Left: PDF */}
          <div className="min-h-0 border-r border-zinc-200 bg-zinc-200 p-3">
            <iframe src={inv.signed_url} title="Invoice PDF" className="size-full rounded-md bg-white shadow-sm" />
          </div>

          {/* Right: review form */}
          <div className="flex min-h-0 flex-col bg-surface">
            <div className="min-h-0 flex-1 space-y-5 overflow-auto p-5">
              {inv.discrepancies.length > 0 ? (
                <div className="space-y-2">
                  {[...inv.discrepancies]
                    .sort((a, b) => (a.severity === b.severity ? 0 : a.severity === "ERROR" ? -1 : 1))
                    .map((d, i) => (
                      <Banner key={i} d={d} />
                    ))}
                </div>
              ) : (
                <div className="flex items-center gap-2 rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-800 ring-1 ring-emerald-200 ring-inset">
                  <Check className="size-4" /> No discrepancies: this invoice reconciled cleanly against its PO.
                </div>
              )}

              {!editable && (
                <p className="rounded-md bg-zinc-50 px-3 py-2 text-xs text-zinc-500 ring-1 ring-zinc-200 ring-inset">
                  This invoice is {inv.status.toLowerCase().replace("_", " ")}; showing its stored values read-only.
                </p>
              )}

              <section>
                <h3 className="mb-2 text-xs font-semibold tracking-wide text-zinc-500 uppercase">Header</h3>
                <div className="grid grid-cols-2 gap-x-3 gap-y-2.5">
                  {HEADER_FIELDS.map((f) => (
                    <div key={f.key} className={f.key === "vendor_name" ? "col-span-2" : ""}>
                      <label className="label">{f.label}</label>
                      {input(f.key, form.header[f.key], (v) => setHeader(f.key, v), {
                        mono: "mono" in f && f.mono,
                        type: "type" in f ? f.type : undefined,
                      })}
                      {changedSet.has(f.key) && <DocErrorToggle path={f.key} on={docErrors.has(f.key)} onToggle={toggleDoc} />}
                    </div>
                  ))}
                </div>
              </section>

              <section>
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-xs font-semibold tracking-wide text-zinc-500 uppercase">Line items</h3>
                  {editable && (
                    <Button
                      variant="ghost"
                      icon={<Plus className="size-3.5" />}
                      onClick={() =>
                        setForm((f) => f && { ...f, lines: [...f.lines, { sku: "", description: "", qty: "", unit_price: "", line_total: "" }] })
                      }
                    >
                      Add line
                    </Button>
                  )}
                </div>
                <div className="space-y-2">
                  {form.lines.map((l, i) => {
                    const linePath = `line_items[${i}]`;
                    const added = changedSet.has(linePath);
                    return (
                      <div key={i} className={`rounded-md border p-2.5 ${added ? "border-sky-300 bg-sky-50/40" : "border-zinc-200"}`}>
                        <div className="grid grid-cols-[110px_1fr_auto] gap-2">
                          <div>
                            <label className="label">SKU</label>
                            {input(`${linePath}.sku`, l.sku, (v) => setLine(i, "sku", v), { mono: true })}
                            {changedSet.has(`${linePath}.sku`) && (
                              <DocErrorToggle path={`${linePath}.sku`} on={docErrors.has(`${linePath}.sku`)} onToggle={toggleDoc} />
                            )}
                          </div>
                          <div>
                            <label className="label">Description</label>
                            {input(`${linePath}.description`, l.description, (v) => setLine(i, "description", v))}
                            {changedSet.has(`${linePath}.description`) && (
                              <DocErrorToggle
                                path={`${linePath}.description`}
                                on={docErrors.has(`${linePath}.description`)}
                                onToggle={toggleDoc}
                              />
                            )}
                          </div>
                          {editable && (
                            <button
                              className="mt-5 self-start rounded p-1.5 text-zinc-400 hover:bg-red-50 hover:text-red-600"
                              title="Remove line"
                              onClick={() => setForm((f) => f && { ...f, lines: f.lines.filter((_, j) => j !== i) })}
                            >
                              <Trash2 className="size-4" />
                            </button>
                          )}
                        </div>
                        <div className="mt-2 grid grid-cols-3 gap-2">
                          {(["qty", "unit_price", "line_total"] as const).map((k) => (
                            <div key={k}>
                              <label className="label flex items-center gap-1">
                                {k === "qty" ? "Qty" : k === "unit_price" ? "Unit price" : "Line total"}
                                {k === "line_total" && checks && (
                                  <MathCheck ok={checks.lineOk[i]} title={checks.lineOk[i] ? "qty × price matches" : "qty × price ≠ line total"} />
                                )}
                              </label>
                              {input(`${linePath}.${k}`, l[k], (v) => setLine(i, k, v), { align: "right" })}
                              {changedSet.has(`${linePath}.${k}`) && (
                                <DocErrorToggle path={`${linePath}.${k}`} on={docErrors.has(`${linePath}.${k}`)} onToggle={toggleDoc} />
                              )}
                            </div>
                          ))}
                        </div>
                        {added && <DocErrorToggle path={linePath} on={docErrors.has(linePath)} onToggle={toggleDoc} />}
                      </div>
                    );
                  })}
                  {form.lines.length === 0 && <p className="text-sm text-zinc-400">No line items extracted.</p>}
                </div>
              </section>

              <section>
                <h3 className="mb-2 text-xs font-semibold tracking-wide text-zinc-500 uppercase">Totals</h3>
                <div className="grid grid-cols-3 gap-2">
                  {TOTAL_FIELDS.map((f) => (
                    <div key={f.key}>
                      <label className="label flex items-center gap-1">
                        {f.label}
                        {f.key === "subtotal" && checks && <MathCheck ok={checks.subtotalOk} title={`Line items sum to ${money(checks.lineSum)}`} />}
                        {f.key === "total_amount" && checks && (
                          <MathCheck ok={checks.totalOk} title={checks.expectedTotal !== null ? `Subtotal + tax = ${money(checks.expectedTotal)}` : ""} />
                        )}
                      </label>
                      {input(f.key, form.header[f.key], (v) => setHeader(f.key, v), { align: "right" })}
                      {changedSet.has(f.key) && <DocErrorToggle path={f.key} on={docErrors.has(f.key)} onToggle={toggleDoc} />}
                    </div>
                  ))}
                </div>
                {checks && (checks.subtotalOk === false || checks.totalOk === false) && (
                  <p className="mt-2 text-xs text-red-600">
                    {checks.subtotalOk === false && <>Line items sum to {money(checks.lineSum)}. </>}
                    {checks.totalOk === false && checks.expectedTotal !== null && <>Subtotal + tax = {money(checks.expectedTotal)}.</>}
                  </p>
                )}
              </section>

              {editable && (
                <section>
                  <label className="label">Reviewer note</label>
                  <textarea
                    className="input min-h-16"
                    placeholder="Why you're approving or rejecting, e.g. 'Vendor total wrong on PDF; confirmed by phone.'"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                  />
                </section>
              )}
            </div>

            {editable && (
              <div className="flex items-center gap-2 border-t border-zinc-200 bg-zinc-50 px-5 py-3">
                <span className="mr-auto text-xs text-zinc-500">
                  {changed.length
                    ? `${changed.length} field${changed.length === 1 ? "" : "s"} corrected${docErrors.size ? ` · ${docErrors.size} marked as document errors` : ""}`
                    : "No corrections. Approve as extracted, or reject."}
                </span>
                <Button variant="danger" onClick={() => void resolve("REJECTED")} loading={submitting === "REJECTED"} disabled={!!submitting}>
                  Reject
                </Button>
                <Button variant="primary" onClick={() => void resolve("APPROVED")} loading={submitting === "APPROVED"} disabled={!!submitting}>
                  {changed.length ? "Save corrections & approve" : "Approve"}
                </Button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** Stored header values of a resolved invoice, in ExtractedInvoice shape. */
function pickStored(d: InvoiceDetail): Partial<ExtractedInvoice> {
  return {
    invoice_number: d.invoice_number,
    vendor_name: d.vendor_name,
    vendor_tax_id: d.vendor_tax_id,
    po_number: d.po_number,
    invoice_date: d.invoice_date,
    currency: d.currency ?? "INR",
    subtotal: d.subtotal,
    tax_amount: d.tax_amount,
    total_amount: d.total_amount,
  };
}
