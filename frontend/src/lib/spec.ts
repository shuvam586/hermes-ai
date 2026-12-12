import type { CanonicalField, ColumnMapping, MappingSpecPayload, TransformOp, TransformOpName } from "../api/types";

export interface FieldMeta {
  field: CanonicalField;
  label: string;
  required: boolean;
  kind: "text" | "number" | "date";
  defaultConstant?: string;
}

/** The canonical_purchase_orders target schema, in display order. */
export const CANONICAL_FIELDS: FieldMeta[] = [
  { field: "po_number", label: "PO number", required: true, kind: "text" },
  { field: "vendor_name", label: "Vendor", required: true, kind: "text" },
  { field: "sku", label: "SKU", required: true, kind: "text" },
  { field: "description", label: "Description", required: false, kind: "text" },
  { field: "ordered_qty", label: "Ordered qty", required: true, kind: "number" },
  { field: "unit_of_measure", label: "Unit", required: false, kind: "text", defaultConstant: "EA" },
  { field: "unit_price", label: "Unit price", required: true, kind: "number" },
  { field: "currency", label: "Currency", required: false, kind: "text", defaultConstant: "INR" },
  { field: "expected_delivery_date", label: "Delivery date", required: false, kind: "date" },
];

export const FIELD_META = Object.fromEntries(CANONICAL_FIELDS.map((f) => [f.field, f])) as Record<
  CanonicalField,
  FieldMeta
>;

export const TRANSFORM_OPS: { op: TransformOpName; label: string; hint: string }[] = [
  { op: "trim", label: "trim", hint: "Strip surrounding whitespace" },
  { op: "uppercase", label: "uppercase", hint: "Convert to upper case" },
  { op: "strip_currency", label: "strip currency", hint: "Remove ₹ $ € £ Rs. INR USD and spaces" },
  { op: "remove_commas", label: "remove commas", hint: "1,45,000.00 → 145000.00" },
  { op: "to_decimal", label: "to decimal", hint: "Parse as an exact decimal; bad cells become null" },
  { op: "multiply", label: "multiply", hint: "Scale by a factor, e.g. 0.001 for grams → KG" },
  { op: "parse_date", label: "parse date", hint: "Parse with a Python strptime format, e.g. %d-%b-%y" },
];

export const DATE_FORMAT_SUGGESTIONS = ["%Y-%m-%d", "%d-%b-%y", "%d/%m/%Y", "%d.%m.%Y", "%m/%d/%Y", "%Y/%m/%d"];

export function newTransform(op: TransformOpName): TransformOp {
  return {
    op,
    factor: op === "multiply" ? 1 : null,
    format: op === "parse_date" ? "%Y-%m-%d" : null,
  };
}

/** One mapping per canonical field, in display order, so the editor always has a row for each. */
export function normalizeSpec(spec: MappingSpecPayload): MappingSpecPayload {
  const byField = new Map(spec.column_mappings.map((m) => [m.target_field, m]));
  return {
    notes: spec.notes ?? null,
    column_mappings: CANONICAL_FIELDS.map(
      ({ field }) =>
        byField.get(field) ?? {
          target_field: field,
          source_col: null,
          transforms: [],
          constant_value: null,
          confidence: 0,
        },
    ).map((m) => ({ ...m, transforms: m.transforms.map((t) => ({ op: t.op, factor: t.factor ?? null, format: t.format ?? null })) })),
  };
}

/** Drops empty rows for optional fields so the saved spec only says what it means. */
export function cleanSpec(spec: MappingSpecPayload): MappingSpecPayload {
  return {
    notes: spec.notes,
    column_mappings: spec.column_mappings.filter(
      (m) => m.source_col || (m.constant_value !== null && m.constant_value !== "") || FIELD_META[m.target_field].required,
    ),
  };
}

export function transformLabel(t: TransformOp): string {
  if (t.op === "multiply") return `× ${t.factor ?? 1}`;
  if (t.op === "parse_date") return `date ${t.format ?? "?"}`;
  return TRANSFORM_OPS.find((o) => o.op === t.op)?.label ?? t.op;
}

export function describeMapping(m: ColumnMapping | undefined): string {
  if (!m) return "—";
  const src = m.source_col ? m.source_col : m.constant_value ? `"${m.constant_value}"` : "—";
  const chain = m.transforms.map(transformLabel).join(" → ");
  return chain ? `${src} → ${chain}` : src;
}

export interface MappingDiff {
  field: CanonicalField;
  before: ColumnMapping | undefined;
  after: ColumnMapping | undefined;
  sourceChanged: boolean;
  transformsChanged: boolean;
  constantChanged: boolean;
}

const sameTransforms = (a: TransformOp[] = [], b: TransformOp[] = []) =>
  a.length === b.length &&
  a.every((t, i) => t.op === b[i].op && (t.factor ?? null) === (b[i].factor ?? null) && (t.format ?? null) === (b[i].format ?? null));

/** Field-by-field comparison of two specs, for the v1 → v2 drift diff. */
export function diffSpecs(before: MappingSpecPayload | null, after: MappingSpecPayload): MappingDiff[] {
  const b = new Map((before?.column_mappings ?? []).map((m) => [m.target_field, m]));
  const a = new Map(after.column_mappings.map((m) => [m.target_field, m]));
  return CANONICAL_FIELDS.map(({ field }) => {
    const x = b.get(field);
    const y = a.get(field);
    return {
      field,
      before: x,
      after: y,
      sourceChanged: (x?.source_col ?? null) !== (y?.source_col ?? null),
      transformsChanged: !sameTransforms(x?.transforms, y?.transforms),
      constantChanged: (x?.constant_value ?? null) !== (y?.constant_value ?? null),
    };
  });
}
