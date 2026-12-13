import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { CoercionWarning, PreviewRow } from "../api/types";
import { PreviewTable } from "./PreviewTable";

const validRow: PreviewRow = {
  po_number: "PO-1",
  vendor_name: "Acme Ltd",
  sku: "SKU-1",
  description: null,
  ordered_qty: "1500.5",
  unit_of_measure: "KG",
  unit_price: "145000",
  currency: "INR",
  expected_delivery_date: "2026-12-20",
};

const warning: CoercionWarning = {
  target_field: "unit_price",
  source_col: "NETPR",
  failed_count: 2,
  failed_pct: 40,
  sample_failed_values: ["abc", "₹x", "1", "2"],
  message: "",
};

describe("PreviewTable", () => {
  it("renders formatted values with required-field markers", () => {
    render(<PreviewTable rows={[validRow]} warnings={[]} />);
    expect(screen.getByText("PO-1")).toBeInTheDocument();
    expect(screen.getByText("Acme Ltd")).toBeInTheDocument();
    expect(screen.getByText("1,500.5")).toBeInTheDocument();
    expect(screen.getByText("1,45,000.00")).toBeInTheDocument();
    expect(screen.getByText((_, el) => el?.tagName === "TH" && el.textContent === "PO number*")).toBeInTheDocument();
    expect(screen.queryByText("No rows to preview.")).not.toBeInTheDocument();
  });

  it("shows null for empty cells", () => {
    render(<PreviewTable rows={[validRow]} warnings={[]} />);
    // description is optional and null -> rendered as "null" in muted zinc
    expect(screen.getAllByText("null")).toHaveLength(1);
  });

  it("lists coercion warnings with count, source column and samples (first 3)", () => {
    render(<PreviewTable rows={[validRow]} warnings={[warning]} />);
    expect(screen.getByText(/unit_price/)).toBeInTheDocument();
    expect(screen.getByText(/2 values/)).toBeInTheDocument();
    expect(screen.getByText("NETPR")).toBeInTheDocument();
    expect(screen.getByText("abc")).toBeInTheDocument();
    expect(screen.getByText("₹x")).toBeInTheDocument();
    expect(screen.queryByText("2")).not.toBeInTheDocument(); // 4th sample is cut off
  });

  it("reports invalid rows that would be skipped", () => {
    const invalid: PreviewRow = { ...validRow, sku: null };
    render(<PreviewTable rows={[validRow]} invalidRows={[invalid]} warnings={[]} />);
    expect(screen.getByText(/1 of the first 2 rows have a null required field/)).toBeInTheDocument();
    // the invalid row's missing required sku cell renders "null" too
    expect(screen.getAllByText("null").length).toBeGreaterThanOrEqual(2);
  });

  it("shows an empty state when there are no rows", () => {
    render(<PreviewTable rows={[]} warnings={[]} />);
    expect(screen.getByText("No rows to preview.")).toBeInTheDocument();
  });

  it("dims while loading", () => {
    const { container } = render(<PreviewTable rows={[validRow]} warnings={[]} loading />);
    expect(container.firstChild).toHaveClass("opacity-50");
  });
});
