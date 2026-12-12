import type {
  ApproveResult,
  Batch,
  BatchDetail,
  Client,
  ExtractedInvoice,
  InvoiceDetail,
  InvoiceStatus,
  InvoiceSummary,
  InvoiceUploadResult,
  MappingSpecPayload,
  MetricsSummary,
  PreviewResult,
  ResolveResult,
  UploadResult,
} from "./types";

const BASE = import.meta.env.VITE_API_BASE ?? "/api";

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
