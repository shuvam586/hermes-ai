import { useState } from "react";
import { ChevronRight, FileText } from "lucide-react";
import { api, waitUntilProcessed } from "../api";
import { IN_FLIGHT } from "../api";
import type { Discrepancy, InvoiceStatus, InvoiceSummary } from "../api";
import { money, ms, relativeTime, toNumber } from "../lib/format";
import { FileDrop } from "./FileDrop";
import { InvoiceReviewer } from "./InvoiceReviewer";
import { Badge, EmptyState, ErrorNote, Spinner, StatusBadge, useLoader, useToast } from "./ui";

const FILTERS: { label: string; status?: InvoiceStatus }[] = [
  { label: "Needs review", status: "NEEDS_REVIEW" },
  { label: "Auto-approved", status: "AUTO_APPROVED" },
  { label: "Approved", status: "APPROVED" },
  { label: "Rejected", status: "REJECTED" },
  { label: "All" },
];

export const CODE_LABEL: Record<Discrepancy["code"], string> = {
  LOW_CONFIDENCE: "low confidence",
  MISSING_REQUIRED_FIELD: "missing field",
  DUPLICATE_INVOICE: "duplicate",
  MATH_MISMATCH: "math mismatch",
  PO_NOT_FOUND: "PO not found",
  PO_CLOSED: "PO closed",
  UNKNOWN_SKU: "unknown SKU",
  PRICE_VARIANCE: "price variance",
  QTY_OVERBILL: "qty overbill",
  CURRENCY_MISMATCH: "currency mismatch",
  VENDOR_MISMATCH: "vendor mismatch",
  PAGES_SKIPPED: "pages skipped",
};

export function DiscrepancyBadges({ discrepancies }: { discrepancies: Discrepancy[] }) {
  const byCode = new Map<string, Discrepancy[]>();
  for (const d of discrepancies) byCode.set(d.code, [...(byCode.get(d.code) ?? []), d]);
  return (
    <div className="flex flex-wrap gap-1">
      {[...byCode.entries()].map(([code, ds]) => (
        <Badge key={code} tone={ds.some((d) => d.severity === "ERROR") ? "red" : "amber"} title={ds.map((d) => d.message).join("\n")}>
          {CODE_LABEL[code as Discrepancy["code"]] ?? code}
          {ds.length > 1 && <span className="opacity-70">×{ds.length}</span>}
        </Badge>
      ))}
    </div>
  );
}

/** Only extracted invoices open in the reviewer; queued and failed ones have nothing to show. */
const reviewable = (inv: InvoiceSummary) => inv.status !== "FAILED" && !IN_FLIGHT.includes(inv.status);

export function InvoiceQueue({ clientId, onChanged }: { clientId: string; onChanged: () => void }) {
  const notify = useToast();
  const [filter, setFilter] = useState(0);
  const status = FILTERS[filter].status;
  const { data: invoices, error, loading, reload } = useLoader(() => api.listInvoices(clientId, status), [clientId, status], 15_000);
  const [uploading, setUploading] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);

  function announce(res: {
    status: InvoiceStatus;
    invoice_number?: string | null;
    discrepancies?: Discrepancy[];
    processing_ms?: number | null;
    extraction_mode?: string | null;
    error?: string | null;
  }) {
    if (res.status === "AUTO_APPROVED") {
      const how = res.extraction_mode === "OCR" ? "OCR fallback" : res.extraction_mode ? `${res.extraction_mode.toLowerCase()} extraction` : "processed";
      notify("success", `Invoice ${res.invoice_number ?? ""} auto-approved`, `0 discrepancies · ${how} in ${ms(res.processing_ms)}.`);
    } else if (res.status === "FAILED") {
      notify("error", "Invoice processing failed", res.error ?? undefined);
    } else {
      notify("warning", `Invoice ${res.invoice_number ?? ""} needs review`, (res.discrepancies ?? []).map((d) => CODE_LABEL[d.code]).join(", "));
    }
  }

  /** Follows a queued upload until the worker is done with it, then announces the result. */
  async function track(invoiceId: string, filename: string) {
    try {
      const inv = await waitUntilProcessed(() => api.getInvoice(invoiceId));
      announce(inv);
      void reload();
      onChanged();
    } catch (e) {
      notify("error", `Lost track of ${filename}`, e instanceof Error ? e.message : String(e));
    }
  }

  async function upload(file: File) {
    setUploading(true);
    try {
      const res = await api.uploadInvoice(clientId, file);
      if (res.deduplicated) {
        notify("warning", "Already uploaded", `This exact file is invoice ${res.invoice_number ?? res.invoice_id} (${res.status.toLowerCase().replace("_", " ")}).`);
      } else {
        notify("success", `Queued ${file.name}`, "A worker is extracting and checking it.");
        void track(res.invoice_id, file.name);
      }
      void reload();
      onChanged();
    } catch (e) {
      notify("error", `Upload of ${file.name} failed`, e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
    }
  }

  return (
    <div className="space-y-4">
      <FileDrop
        accept="application/pdf,.pdf"
        onFile={upload}
        busy={uploading}
        busyLabel="Extracting and reconciling… (scanned PDFs use the vision model and can take 20–30 s)"
        title="Upload a vendor invoice PDF"
        hint="Digital or scanned. Checked against canonical POs for math, duplicates, PO and SKU, price variance and cumulative quantity."
      />

      <div className="card overflow-hidden">
        <div className="flex flex-wrap items-center gap-1 border-b border-zinc-200 px-3 py-2">
          {FILTERS.map((f, i) => (
            <button
              key={f.label}
              onClick={() => setFilter(i)}
              aria-pressed={i === filter}
              className={`rounded-md px-2.5 py-1 text-sm font-medium transition ${
                i === filter ? "bg-zinc-900 text-surface" : "text-zinc-600 hover:bg-zinc-100"
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
        {error ? (
          <div className="p-4">
            <ErrorNote error={error} />
          </div>
        ) : null}
        {loading && !invoices ? (
          <Spinner />
        ) : invoices && invoices.length === 0 ? (
          <EmptyState icon={<FileText className="size-10" />} title={status ? `No ${FILTERS[filter].label.toLowerCase()} invoices` : "No invoices yet"}>
            {status === "NEEDS_REVIEW" ? "Nothing waiting for a human. Every recent invoice reconciled cleanly." : "Upload a PDF above."}
          </EmptyState>
        ) : (
          <div className="overflow-auto">
            <table className="min-w-full divide-y divide-zinc-200">
              <thead className="bg-zinc-50">
                <tr>
                  <th className="th">Invoice</th>
                  <th className="th">Vendor</th>
                  <th className="th">PO</th>
                  <th className="th text-right">Total</th>
                  <th className="th text-right">Confidence</th>
                  <th className="th">Status</th>
                  <th className="th">Discrepancies</th>
                  <th className="th text-right">Received</th>
                  <th className="th w-8" />
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100">
                {invoices?.map((inv: InvoiceSummary) => {
                  const conf = toNumber(inv.extraction_confidence);
                  return (
                    <tr
                      key={inv.id}
                      onClick={() => reviewable(inv) && setOpenId(inv.id)}
                      className={reviewable(inv) ? "cursor-pointer hover:bg-zinc-50" : ""}
                    >
                      <td className="td font-mono text-xs font-medium">{inv.invoice_number ?? <span className="text-red-500">missing</span>}</td>
                      <td className="td max-w-56 truncate" title={inv.vendor_name ?? ""}>
                        {inv.vendor_name ?? "—"}
                      </td>
                      <td className="td font-mono text-xs">{inv.po_number ?? <span className="text-zinc-400">—</span>}</td>
                      <td className="td text-right">{money(inv.total_amount, inv.currency)}</td>
                      <td className={`td text-right ${conf !== null && conf < 0.85 ? "text-amber-700" : "text-zinc-500"}`}>
                        {conf === null ? "—" : `${Math.round(conf * 100)}%`}
                      </td>
                      <td className="td">
                        <StatusBadge status={inv.status} />
                      </td>
                      <td className="td">
                        {inv.status === "FAILED" ? (
                          <span className="block max-w-72 truncate text-xs text-red-700" title={inv.error ?? ""}>
                            {inv.error ?? "failed"}
                          </span>
                        ) : IN_FLIGHT.includes(inv.status) ? (
                          <span className="text-xs text-zinc-400">waiting for worker</span>
                        ) : inv.discrepancies.length ? (
                          <DiscrepancyBadges discrepancies={inv.discrepancies} />
                        ) : (
                          <span className="text-xs text-zinc-400">none</span>
                        )}
                      </td>
                      <td className="td text-right text-zinc-500">{relativeTime(inv.created_at)}</td>
                      <td className="td text-zinc-400">{reviewable(inv) && <ChevronRight className="size-4" />}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {openId && (
        <InvoiceReviewer
          invoiceId={openId}
          onClose={() => setOpenId(null)}
          onResolved={() => {
            setOpenId(null);
            void reload();
            onChanged();
          }}
        />
      )}
    </div>
  );
}
