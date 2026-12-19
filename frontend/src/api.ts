// Typed client for the FastAPI backend, and the shapes it returns.
//
// Types mirror backend/app/models.py and the route responses in backend/app/main.py.
// Decimals arrive as strings (Pydantic JSON mode) or numbers (FastAPI's encoder
// for raw rows), so numeric fields are typed `Num` and formatted through lib/format.ts.

// ---------------- Mapping specs and onboarding ----------------

export type Num = string | number;

export type CanonicalField =
  | "po_number"
  | "vendor_name"
  | "sku"
  | "description"
  | "ordered_qty"
  | "unit_of_measure"
  | "unit_price"
  | "currency"
  | "expected_delivery_date";

export type TransformOpName =
  | "trim"
  | "uppercase"
  | "strip_currency"
  | "remove_commas"
  | "to_decimal"
  | "multiply"
  | "parse_date";

export interface TransformOp {
  op: TransformOpName;
  factor: number | null;
  format: string | null;
}

export interface ColumnMapping {
  target_field: CanonicalField;
  source_col: string | null;
  transforms: TransformOp[];
  constant_value: string | null;
  confidence: number;
}

export interface MappingSpecPayload {
  column_mappings: ColumnMapping[];
  notes: string | null;
}

export interface ColumnProfile {
  column_name: string;
  inferred_dtype: "numeric_like" | "date_like" | "string" | "mixed";
  null_pct: number;
  unique_count: number;
  sample_values: string[];
}

export interface FileProfile {
  header_row_index: number;
  header_fingerprint: string;
  row_count: number;
  columns: ColumnProfile[];
}

export interface CoercionWarning {
  target_field: CanonicalField;
  source_col: string;
  failed_count: number;
  failed_pct: number;
  sample_failed_values: string[];
  message: string;
}

export interface DriftReport {
  drift_type: "STRUCTURAL" | "SEMANTIC";
  matched_spec_id: string;
  matched_spec_version: number;
  jaccard_similarity: number | null;
  missing_columns: string[];
  new_columns: string[];
  rename_candidates: Record<string, string>;
  failing_fields: Record<
    string,
    {
      source_col: string;
      newly_null_pct: number;
      post_coercion_null_pct: number | null;
      raw_null_pct: number | null;
      threshold: number;
      sample_raw_values: string[];
    }
  >;
}

export type PreviewRow = Record<CanonicalField, Num | null>;

/** QUEUED until the worker picks the batch up, PROCESSING while it runs. */
export type BatchStatus = "QUEUED" | "PROCESSING" | "PENDING_MAPPING" | "DRIFT_QUARANTINED" | "COMPLETED" | "FAILED";

/** Uploads are stored and queued for the worker: poll getBatch(batch_id) for the result. */
export interface UploadResult {
  batch_id: string;
  status: "QUEUED";
}

export interface PreviewResult {
  profile: FileProfile;
  preview_rows: PreviewRow[];
  coercion_warnings: CoercionWarning[];
  invalid_sample_count: number;
  invalid_rows: PreviewRow[];
  field_null_rates: Record<string, number>;
  /** Fields where over 5% of values fail to convert; approval is refused until they're fixed. */
  blocking_fields?: string[];
}

export interface ApproveResult {
  batch_id: string;
  spec_id: string;
  version: number;
  status: "COMPLETED";
  rows_total: number;
  rows_loaded: number;
  execution_ms: number;
  compile_ms: number;
}

export interface Batch {
  id: string;
  client_id: string;
  spec_id: string | null;
  original_filename: string;
  header_fingerprint: string | null;
  status: BatchStatus;
  /** Why a FAILED batch failed. */
  error: string | null;
  drift_report: DriftReport | null;
  draft_spec: MappingSpecPayload | null;
  rows_total: number | null;
  rows_loaded: number | null;
  execution_ms: number | null;
  compile_ms: Num | null;
  created_at: string;
  /** Up to 20 rows the load dropped (a required value blank or unconvertible). */
  dropped_rows?: PreviewRow[] | null;
}

export interface BatchDetail extends Batch {
  existing_spec: MappingSpecPayload | null;
  existing_spec_version: number | null;
}

export interface Client {
  id: string;
  name: string;
  code: string;
  created_at: string;
}

// ---------------- Invoices ----------------

export type InvoiceStatus = "QUEUED" | "PROCESSING" | "AUTO_APPROVED" | "NEEDS_REVIEW" | "APPROVED" | "REJECTED" | "FAILED";

/** Statuses of a row a worker has not finished yet. */
export const IN_FLIGHT: readonly string[] = ["QUEUED", "PROCESSING"];

export type DiscrepancyCode =
  | "LOW_CONFIDENCE"
  | "MISSING_REQUIRED_FIELD"
  | "DUPLICATE_INVOICE"
  | "MATH_MISMATCH"
  | "PO_NOT_FOUND"
  | "PO_CLOSED"
  | "UNKNOWN_SKU"
  | "PRICE_VARIANCE"
  | "QTY_OVERBILL"
  | "CURRENCY_MISMATCH"
  | "VENDOR_MISMATCH"
  | "PAGES_SKIPPED";

export interface Discrepancy {
  code: DiscrepancyCode;
  severity: "ERROR" | "WARNING";
  field_path: string;
  message: string;
  expected_value: string | null;
  actual_value: string | null;
}

export interface ExtractedLineItem {
  sku: string | null;
  description: string | null;
  qty: Num | null;
  unit_price: Num | null;
  line_total: Num | null;
}

export interface ExtractedInvoice {
  invoice_number: string | null;
  vendor_name: string | null;
  vendor_tax_id: string | null;
  po_number: string | null;
  invoice_date: string | null;
  currency: string;
  subtotal: Num | null;
  tax_amount: Num | null;
  total_amount: Num | null;
  line_items: ExtractedLineItem[];
  extraction_confidence: number;
}

export interface InvoiceSummary {
  id: string;
  client_id: string;
  invoice_number: string | null;
  vendor_name: string | null;
  po_number: string | null;
  invoice_date: string | null;
  currency: string | null;
  total_amount: Num | null;
  extraction_confidence: Num | null;
  status: InvoiceStatus;
  discrepancies: Discrepancy[];
  processing_ms: number | null;
  created_at: string;
  /** Why a FAILED invoice failed. */
  error: string | null;
  /** How it was read: PDF text layer, vision model, or local OCR when the vision model was down. */
  extraction_mode?: ExtractionMode | null;
}

export type ExtractionMode = "TEXT" | "VISION" | "OCR";

export interface InvoiceDetail extends InvoiceSummary {
  file_hash: string;
  storage_path: string;
  vendor_tax_id: string | null;
  subtotal: Num | null;
  tax_amount: Num | null;
  raw_extraction: ExtractedInvoice;
  line_items: (ExtractedLineItem & { id: string })[];
  signed_url: string;
}

/**
 * Normally QUEUED: poll getInvoice(invoice_id). For the exact same file again,
 * `deduplicated` is set and the existing invoice is returned; nothing is queued.
 */
export interface InvoiceUploadResult {
  invoice_id: string;
  status: InvoiceStatus;
  invoice_number?: string | null;
  discrepancies?: Discrepancy[];
  deduplicated?: boolean;
}

export interface ResolveResult {
  invoice_id: string;
  status: "APPROVED" | "REJECTED";
  corrections_logged: number;
  document_corrections: number;
}

export interface MetricsSummary {
  total_invoices: number;
  auto_approved_invoices: number;
  needs_review_invoices: number;
  auto_approval_rate_pct: number;
  avg_invoice_ms: number;
  total_batches: number;
  completed_batches: number;
  drift_events: number;
  drift_quarantined_open: number;
  drift_recoveries: number;
  p50_compiled_batch_ms: number;
  p95_compiled_batch_ms: number;
  p50_batch_request_ms: number;
  audit_corrections_logged: number;
  reviewed_invoices: number;
  field_extraction_accuracy_pct: number | null;
  extraction_corrections: number;
  document_corrections: number;
}

// ---------------- Client ----------------

const BASE = import.meta.env.VITE_API_BASE ?? "/api";

/** True when the server refused a mapping spec because it can't run (422 from preview or approve). */
export function isSpecError(e: unknown): boolean {
  return e instanceof ApiError && e.status === 422;
}

export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, init);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

function upload(clientId: string, file: File): RequestInit {
  const form = new FormData();
  form.append("client_id", clientId);
  form.append("file", file);
  return { method: "POST", body: form };
}

const query = (params: Record<string, string | undefined>) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : "";
};

/**
 * Polls `load` until the row leaves QUEUED / PROCESSING (the worker has finished
 * with it), then returns it. Gives up after `timeoutMs`.
 */
export async function waitUntilProcessed<T extends { status: string }>(
  load: () => Promise<T>,
  intervalMs = 1500,
  timeoutMs = 10 * 60_000,
): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const row = await load();
    if (!IN_FLIGHT.includes(row.status)) return row;
    if (Date.now() > deadline) throw new Error("Still processing after 10 minutes; check the worker.");
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}

export const api = {
  // Clients
  listClients: () => request<Client[]>("/clients"),
  createClient: (name: string, code: string) => request<Client>("/clients", json({ name, code })),

  // Onboarding
  uploadErp: (clientId: string, file: File) => request<UploadResult>("/onboarding/upload", upload(clientId, file)),
  listBatches: (clientId?: string) => request<Batch[]>(`/onboarding/batches${query({ client_id: clientId })}`),
  getBatch: (batchId: string) => request<BatchDetail>(`/onboarding/batches/${batchId}`),
  previewSpec: (batchId: string, spec: MappingSpecPayload) =>
    request<PreviewResult>("/onboarding/specs/preview", json({ batch_id: batchId, spec_payload: spec })),
  approveSpec: (batchId: string, spec: MappingSpecPayload) =>
    request<ApproveResult>("/onboarding/specs/approve", json({ batch_id: batchId, spec_payload: spec })),

  // Invoices
  uploadInvoice: (clientId: string, file: File) =>
    request<InvoiceUploadResult>("/invoices/upload", upload(clientId, file)),
  listInvoices: (clientId: string, status?: InvoiceStatus) =>
    request<InvoiceSummary[]>(`/invoices${query({ client_id: clientId, status })}`),
  getInvoice: (id: string) => request<InvoiceDetail>(`/invoices/${id}`),
  resolveInvoice: (
    id: string,
    body: {
      decision: "APPROVED" | "REJECTED";
      corrected_data: ExtractedInvoice;
      reviewer_note: string | null;
      document_error_fields: string[];
    },
  ) => request<ResolveResult>(`/invoices/${id}/resolve`, json(body)),

  // Metrics
  metrics: () => request<MetricsSummary>("/metrics/summary"),
};
