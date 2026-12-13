import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { MetricsSummary } from "../api/types";

vi.mock("../api/client", () => ({
  api: { metrics: vi.fn() },
}));

import { api } from "../api/client";
import { OpsMetricsBar } from "./OpsMetricsBar";

const metricsMock = vi.mocked(api.metrics);

const summary: MetricsSummary = {
  total_invoices: 110,
  auto_approved_invoices: 65,
  needs_review_invoices: 43,
  auto_approval_rate_pct: 59.1,
  avg_invoice_ms: 5941.7,
  total_batches: 184,
  completed_batches: 179,
  drift_events: 16,
  drift_quarantined_open: 3,
  drift_recoveries: 13,
  p50_compiled_batch_ms: 19,
  p95_compiled_batch_ms: 37,
  p50_batch_request_ms: 717,
  audit_corrections_logged: 5,
  reviewed_invoices: 2,
  field_extraction_accuracy_pct: 85.7,
  extraction_corrections: 4,
  document_corrections: 1,
};

beforeEach(() => {
  metricsMock.mockReset();
});

describe("OpsMetricsBar", () => {
  it("renders the four KPIs from the API response", async () => {
    metricsMock.mockResolvedValue(summary);
    render(<OpsMetricsBar refreshKey={0} />);

    expect(await screen.findByText("59.1%")).toBeInTheDocument();
    expect(screen.getByText("65 of 110 · 43 awaiting review")).toBeInTheDocument();
    expect(screen.getByText("19 ms")).toBeInTheDocument();
    expect(screen.getByText("13")).toBeInTheDocument();
    expect(screen.getByText("85.7%")).toBeInTheDocument();
    expect(screen.getByText("2 reviewed · 4 misreads · 1 document errors")).toBeInTheDocument();
    expect(metricsMock).toHaveBeenCalledTimes(1);
  });

  it("shows placeholders while loading, then swaps in values", async () => {
    metricsMock.mockResolvedValue(summary);
    render(<OpsMetricsBar refreshKey={0} />);
    // first paint: dashes, values arrive asynchronously
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    expect(await screen.findByText("85.7%")).toBeInTheDocument();
  });

  it("shows an error banner when the API is unreachable and no data loaded yet", async () => {
    metricsMock.mockRejectedValue(new Error("Network down"));
    render(<OpsMetricsBar refreshKey={0} />);
    expect(await screen.findByText(/Metrics unavailable: Network down/)).toBeInTheDocument();
  });
});
