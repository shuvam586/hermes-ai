import { describe, expect, it } from "vitest";
import type { ColumnMapping, MappingSpecPayload, TransformOp, TransformOpName } from "../api/types";
import { CANONICAL_FIELDS, cleanSpec, describeMapping, diffSpecs, newTransform, normalizeSpec, transformLabel } from "./spec";

function mapping(partial: Partial<ColumnMapping> & Pick<ColumnMapping, "target_field">): ColumnMapping {
  return { source_col: null, transforms: [], constant_value: null, confidence: 0, ...partial };
}

function op(name: TransformOpName, factor: number | null = null, format: string | null = null): TransformOp {
  return { op: name, factor, format };
}

describe("newTransform", () => {
  it("seeds a factor for multiply and a format for parse_date only", () => {
    expect(newTransform("multiply")).toEqual({ op: "multiply", factor: 1, format: null });
    expect(newTransform("parse_date")).toEqual({ op: "parse_date", factor: null, format: "%Y-%m-%d" });
    expect(newTransform("trim")).toEqual({ op: "trim", factor: null, format: null });
  });
});

describe("normalizeSpec", () => {
  it("fills one row per canonical field in display order", () => {
    const spec: MappingSpecPayload = {
      notes: null,
      column_mappings: [mapping({ target_field: "unit_price", source_col: "NETPR", transforms: [op("to_decimal")] })],
    };
    const normalized = normalizeSpec(spec);
    expect(normalized.column_mappings.map((m) => m.target_field)).toEqual(CANONICAL_FIELDS.map((f) => f.field));
    const price = normalized.column_mappings.find((m) => m.target_field === "unit_price");
    expect(price?.source_col).toBe("NETPR");
    const missing = normalized.column_mappings.find((m) => m.target_field === "sku");
    expect(missing).toEqual({ target_field: "sku", source_col: null, transforms: [], constant_value: null, confidence: 0 });
  });

  it("fills missing transform params with null and preserves notes", () => {
    const spec = {
      notes: "from LLM",
      column_mappings: [mapping({ target_field: "po_number", source_col: "EBELN", transforms: [{ op: "trim" } as TransformOp] })],
    } as MappingSpecPayload;
    const normalized = normalizeSpec(spec);
    expect(normalized.notes).toBe("from LLM");
    expect(normalized.column_mappings[0]?.transforms).toEqual([op("trim")]);
  });
});

describe("cleanSpec", () => {
  it("keeps required fields, sourced fields and non-empty constants; drops the rest", () => {
    const spec: MappingSpecPayload = {
      notes: null,
      column_mappings: [
        mapping({ target_field: "po_number" }), // required, even when empty
        mapping({ target_field: "description" }), // optional + empty -> dropped
        mapping({ target_field: "currency", constant_value: "INR" }), // constant -> kept
        mapping({ target_field: "unit_of_measure", constant_value: "" }), // empty constant -> dropped
        mapping({ target_field: "vendor_name", source_col: "NAME1" }), // sourced -> kept
      ],
    };
    expect(cleanSpec(spec).column_mappings.map((m) => m.target_field)).toEqual(["po_number", "currency", "vendor_name"]);
  });
});

describe("transformLabel / describeMapping", () => {
  it("labels parameterized transforms with their values", () => {
    expect(transformLabel(op("multiply", 0.001))).toBe("× 0.001");
    expect(transformLabel(op("multiply"))).toBe("× 1");
    expect(transformLabel(op("parse_date", null, "%d-%b-%y"))).toBe("date %d-%b-%y");
    expect(transformLabel(op("parse_date"))).toBe("date ?");
    expect(transformLabel(op("trim"))).toBe("trim");
  });

  it("falls back to the raw op name for unknown ops", () => {
    expect(transformLabel(op("bogus" as TransformOpName))).toBe("bogus");
  });

  it("describes a source with its transform chain", () => {
    const m = mapping({ target_field: "po_number", source_col: "EBELN", transforms: [op("trim"), op("uppercase")] });
    expect(describeMapping(m)).toBe("EBELN → trim → uppercase");
    expect(describeMapping(mapping({ target_field: "sku", source_col: "MATNR" }))).toBe("MATNR");
  });

  it("describes constants quoted, and empty mappings as a dash", () => {
    expect(describeMapping(mapping({ target_field: "currency", constant_value: "INR" }))).toBe('"INR"');
    expect(describeMapping(mapping({ target_field: "description" }))).toBe("—");
    expect(describeMapping(undefined)).toBe("—");
  });
});

describe("diffSpecs", () => {
  const before: MappingSpecPayload = {
    notes: null,
    column_mappings: [
      mapping({ target_field: "po_number", source_col: "EBELN" }),
      mapping({ target_field: "ordered_qty", source_col: "MENGE", transforms: [op("multiply", 1)] }),
      mapping({ target_field: "currency", constant_value: "INR" }),
    ],
  };

  it("flags source, transform and constant changes per field", () => {
    const after: MappingSpecPayload = {
      notes: null,
      column_mappings: [
        mapping({ target_field: "po_number", source_col: "PO_NO" }),
        mapping({ target_field: "ordered_qty", source_col: "MENGE", transforms: [op("multiply", 0.001)] }),
        mapping({ target_field: "currency", constant_value: "USD" }),
        mapping({ target_field: "sku", source_col: "MATNR" }),
      ],
    };
    const diff = Object.fromEntries(diffSpecs(before, after).map((d) => [d.field, d]));
    expect(diff.po_number?.sourceChanged).toBe(true);
    expect(diff.po_number?.transformsChanged).toBe(false);
    expect(diff.ordered_qty?.transformsChanged).toBe(true);
    expect(diff.ordered_qty?.sourceChanged).toBe(false);
    expect(diff.currency?.constantChanged).toBe(true);
    expect(diff.sku?.before).toBeUndefined();
    expect(diff.sku?.sourceChanged).toBe(true);
    expect(diff.vendor_name?.sourceChanged).toBe(false);
  });

  it("treats a null before-spec as all-new", () => {
    const after: MappingSpecPayload = { notes: null, column_mappings: [mapping({ target_field: "sku", source_col: "MATNR" })] };
    const diff = diffSpecs(null, after);
    expect(diff).toHaveLength(CANONICAL_FIELDS.length);
    expect(diff.find((d) => d.field === "sku")?.sourceChanged).toBe(true);
    expect(diff.find((d) => d.field === "po_number")?.sourceChanged).toBe(false);
  });

  it("treats a missing factor and null factor as the same transform", () => {
    const a: MappingSpecPayload = {
      notes: null,
      column_mappings: [mapping({ target_field: "ordered_qty", transforms: [{ op: "multiply" } as TransformOp] })],
    };
    const b: MappingSpecPayload = {
      notes: null,
      column_mappings: [mapping({ target_field: "ordered_qty", transforms: [op("multiply")] })],
    };
    expect(diffSpecs(a, b).find((d) => d.field === "ordered_qty")?.transformsChanged).toBe(false);
  });
});
