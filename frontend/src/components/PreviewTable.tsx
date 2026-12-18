import { AlertTriangle } from "lucide-react";
import type { CanonicalField, CoercionWarning, PreviewRow } from "../api/types";
import { cellText, money, qty } from "../lib/format";
import { CANONICAL_FIELDS } from "../lib/spec";

function renderCell(field: CanonicalField, value: PreviewRow[CanonicalField]) {
  if (value === null || value === undefined || value === "") return null;
  if (field === "unit_price") return money(value);
  if (field === "ordered_qty") return qty(value);
  return cellText(value);
}

/** Post-transform rows as they would land in canonical_purchase_orders. */
export function PreviewTable({
  rows,
  invalidRows = [],
  warnings,
  loading = false,
}: {
  rows: PreviewRow[];
  invalidRows?: PreviewRow[];
  warnings: CoercionWarning[];
  loading?: boolean;
}) {
  const warned = new Set(warnings.map((w) => w.target_field));
  const all = [...rows.map((row) => ({ row, invalid: false })), ...invalidRows.map((row) => ({ row, invalid: true }))];

  return (
    <div className={`flex min-h-0 flex-col gap-2 transition-opacity ${loading ? "opacity-50" : ""}`}>
      {warnings.length > 0 && (
        <ul className="space-y-1">
          {warnings.map((w) => (
            <li key={w.target_field} className="flex items-start gap-2 rounded-md bg-amber-50 px-3 py-1.5 text-xs text-amber-900 ring-1 ring-amber-200 ring-inset">
              <AlertTriangle className="mt-px size-3.5 shrink-0 text-amber-600" />
              <span>
                <b>{w.target_field}</b>: {w.failed_count} value{w.failed_count === 1 ? "" : "s"} in <code className="font-mono">{w.source_col}</code> failed
                to convert, e.g.{" "}
                {w.sample_failed_values.slice(0, 3).map((v, i) => (
                  <code key={i} className="mr-1 rounded bg-surface px-1 font-mono ring-1 ring-amber-200">
                    {v}
                  </code>
                ))}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="min-h-0 overflow-auto rounded-md border border-zinc-200">
        <table className="min-w-full divide-y divide-zinc-200">
          <thead className="sticky top-0 bg-zinc-50">
            <tr>
              {CANONICAL_FIELDS.map((f) => (
                <th key={f.field} className={`th ${warned.has(f.field) ? "text-amber-700" : ""}`}>
                  {f.label}
                  {f.required && <span className="text-red-500">*</span>}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100 bg-surface">
            {all.length === 0 && (
              <tr>
                <td colSpan={CANONICAL_FIELDS.length} className="td py-6 text-center text-zinc-500">
                  No rows to preview.
                </td>
              </tr>
            )}
            {all.map(({ row, invalid }, i) => (
              <tr key={i} className={invalid ? "bg-red-50/40" : ""} title={invalid ? "Skipped: a required field is null" : undefined}>
                {CANONICAL_FIELDS.map((f) => {
                  const shown = renderCell(f.field, row[f.field]);
                  const numeric = f.kind === "number";
                  return (
                    <td
                      key={f.field}
                      className={`td max-w-56 truncate ${numeric ? "text-right" : ""} ${
                        shown === null ? (f.required ? "bg-red-50" : "") : ""
                      }`}
                      title={cellText(row[f.field])}
                    >
                      {shown ?? <span className={f.required ? "text-red-500" : "text-zinc-300"}>null</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {invalidRows.length > 0 && (
        <p className="text-xs text-red-700">
          {invalidRows.length} of the first {rows.length + invalidRows.length} rows have a null required field and would be
          skipped (shaded red).
        </p>
      )}
    </div>
  );
}
