// Mirrors backend/app/schemas.py and the route responses. Decimals arrive as
// strings (Pydantic JSON mode) or numbers (FastAPI's encoder for raw rows), so
// numeric fields are typed `Num` and formatted through lib/format.ts.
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

export type BatchStatus = "PENDING_MAPPING" | "DRIFT_QUARANTINED" | "COMPLETED" | "FAILED";

export interface UploadCompleted {
  batch_id: string;
  status: "COMPLETED";
  spec_id: string;
  spec_version: number;
  rows_total: number;
  rows_loaded: number;
  execution_ms: number;
  compile_ms: number;
}

export interface UploadPending {
  batch_id: string;
  status: "PENDING_MAPPING";
  profile: FileProfile;
  draft_spec: MappingSpecPayload;
  preview_rows: PreviewRow[];
  coercion_warnings: CoercionWarning[];
  field_null_rates: Record<string, number>;
}

export interface UploadQuarantined {
  batch_id: string;
  status: "DRIFT_QUARANTINED";
  profile: FileProfile;
  drift_report: DriftReport;
  existing_spec: MappingSpecPayload;
  draft_spec: MappingSpecPayload;
  preview_rows: PreviewRow[];
  coercion_warnings: CoercionWarning[];
}

export type UploadResult = UploadCompleted | UploadPending | UploadQuarantined;

export interface PreviewResult {
  profile: FileProfile;
  preview_rows: PreviewRow[];
  coercion_warnings: CoercionWarning[];
  invalid_sample_count: number;
  invalid_rows: PreviewRow[];
  field_null_rates: Record<string, number>;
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
  header_fingerprint: string;
  status: BatchStatus;
  drift_report: DriftReport | null;
  draft_spec: MappingSpecPayload | null;
  rows_total: number | null;
  rows_loaded: number | null;
  execution_ms: number | null;
  compile_ms: Num | null;
  created_at: string;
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

export type InvoiceStatus = "AUTO_APPROVED" | "NEEDS_REVIEW" | "APPROVED" | "REJECTED";

export type DiscrepancyCode =
  | "LOW_CONFIDENCE"
  | "MISSING_REQUIRED_FIELD"
  | "DUPLICATE_INVOICE"
  | "MATH_MISMATCH"
  | "PO_NOT_FOUND"
  | "PO_CLOSED"
  | "UNKNOWN_SKU"
  | "PRICE_VARIANCE"
  | "QTY_OVERBILL";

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
}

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

export interface InvoiceUploadResult {
  invoice_id: string;
  status: InvoiceStatus;
  extraction_mode?: "TEXT" | "VISION";
  invoice_number: string | null;
  discrepancies: Discrepancy[];
  processing_ms?: number;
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
